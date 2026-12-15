<#
.SYNOPSIS
    Richtet Savekeeper OLED vom PC aus ein und legt bei Bedarf einen Switch-2-Stand als JKSV-Sicherung auf die OLED.

.DESCRIPTION
    Laeuft unter Windows PowerShell 5.1 und PowerShell 7 und braucht nur das in Windows enthaltene curl.exe.
    Schritte, jeweils mit Rueckfrage:
      1. Savekeeper-Server pruefen (Version, UNSS_ENABLED, Passwort).
      2. FTP der OLED pruefen und eine vorhandene config.txt als Vorgabe lesen.
      3. Optional ein Spiel waehlen, am Server eine neue Sicherung anstossen und die Benutzer-ID ermitteln.
      4. config.txt und Savekeeper.nro nach sdmc:/switch/Savekeeper/ hochladen.
      5. Pruefen, welche Spiele der Server der OLED-App fuer dieses Profil anbietet.
      6. Optional den neuesten Switch-2-Stand des Spiels als JKSV-Sicherung nach sdmc:/JKSV/<Spiel>/ legen.
    Auf der Konsole wird nichts ueberschrieben: Wiederherstellen machst du selbst in JKSV.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup-oled.ps1 -Server http://192.168.1.20:8080 -Oled 192.168.1.30 -Game "Inner World"
#>
[CmdletBinding()]
param(
    # Adresse des Savekeeper-Servers, z. B. http://192.168.1.20:8080
    [string]$Server = "",
    # IP-Adresse der OLED (FTP muss laufen, z. B. ftpd)
    [string]$Oled = "",
    [int]$FtpPort = 5000,
    [string]$FtpUser = "",
    [string]$FtpPassword = "",
    # Teil des Spielnamens oder die Title-ID; leer = nur die App einrichten
    [string]$Game = "",
    # Profilname auf der OLED, genau wie im Benutzermenue
    [string]$ProfileName = "",
    # 32-stellige Benutzer-ID aus dem Switch-2-Ordner lfs-save
    [string]$UserId = "",
    # UNSS_PASSWORD oder WEB_PASSWORD des Servers, falls gesetzt
    [string]$Password = "",
    # Pfad zur Savekeeper.nro; leer = neben dem Skript, im aktuellen Ordner oder in Downloads suchen
    [string]$Nro = "",
    # Alle Rueckfragen mit Ja beantworten
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
$Utf8 = New-Object System.Text.UTF8Encoding $false
$Work = Join-Path ([IO.Path]::GetTempPath()) ("savekeeper-oled-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $Work | Out-Null

function Say([string]$Text, [string]$Color = "Gray") { Write-Host $Text -ForegroundColor $Color }
function Step([string]$Text) { Write-Host ""; Write-Host "== $Text" -ForegroundColor Cyan }
function Ok([string]$Text) { Say "   OK  $Text" Green }
function Warn([string]$Text) { Say "   !!  $Text" Yellow }
function Fail([string]$Text) { throw $Text }

function Ask([string]$Question, [string]$Default = "") {
    $hint = ""
    if ($Default) { $hint = " [$Default]" }
    if ($Yes -and $Default) { Say "   $Question$hint -> $Default"; return $Default }
    $answer = Read-Host "   $Question$hint"
    if (-not $answer) { return $Default }
    return $answer.Trim()
}

function Agree([string]$Question) {
    if ($Yes) { Say "   $Question -> ja"; return $true }
    $answer = Read-Host "   $Question [J/n]"
    return ($answer -notmatch '^\s*(n|nein|no)\s*$')
}

function Pick([string]$Question, [object[]]$Items, [scriptblock]$Label) {
    if ($Items.Count -eq 1) { return $Items[0] }
    for ($i = 0; $i -lt $Items.Count; $i++) { Say ("   {0,2}) {1}" -f ($i + 1), (& $Label $Items[$i])) }
    if ($Yes) { Fail "$Question - mehrere Moeglichkeiten, bitte ohne -Yes starten oder genauer angeben" }
    while ($true) {
        $answer = Read-Host "   $Question (Nummer)"
        $number = 0
        if ([int]::TryParse($answer, [ref]$number) -and $number -ge 1 -and $number -le $Items.Count) {
            return $Items[$number - 1]
        }
    }
}

function When([string]$Iso) {
    if (-not $Iso) { return "nie" }
    return [DateTimeOffset]::Parse($Iso, [Globalization.CultureInfo]::InvariantCulture).ToLocalTime().ToString("dd.MM.yyyy HH:mm")
}

# ---------------------------------------------------------------- curl

$Curl = Get-Command curl.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $Curl) { $Curl = Get-Command curl -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1 }
if (-not $Curl) { Fail "curl.exe fehlt (ab Windows 10 1803 enthalten)." }
$Curl = $Curl.Source

function Run-Curl([string[]]$Arguments) {
    $ErrorActionPreference = "Continue"
    $output = & $Curl @Arguments 2>&1
    return [pscustomobject]@{ Exit = $LASTEXITCODE; Output = ($output | Out-String).Trim() }
}

$CurlHints = @{
    3 = "Adresse falsch geschrieben"; 6 = "Adresse unbekannt"; 7 = "keine Verbindung (IP, Port, Dienst laeuft?)";
    9 = "Ordner fehlt"; 19 = "Datei fehlt"; 28 = "Zeitueberschreitung (anderes Netz, Firewall?)";
    67 = "FTP-Anmeldung abgelehnt"; 78 = "Datei fehlt"
}
function Curl-Error([object]$Result) {
    $hint = $CurlHints[[int]$Result.Exit]
    if (-not $hint) { $hint = $Result.Output }
    return "curl $($Result.Exit): $hint"
}

# ---------------------------------------------------------------- server (HTTP)

function Server-Request([string]$Path, [string]$OutFile, [string]$Method = "GET", [hashtable]$Headers = @{}) {
    $arguments = @("-sS", "-o", $OutFile, "-w", "%{http_code}", "--connect-timeout", "6", "--max-time", "300", "-X", $Method)
    if ($script:Password) { $arguments += @("-u", "oled:$($script:Password)") }
    foreach ($name in $Headers.Keys) { $arguments += @("-H", "${name}: $($Headers[$name])") }
    $arguments += ($script:Server + $Path)
    $result = Run-Curl $arguments
    if ($result.Exit -ne 0) { Fail "Server $($script:Server) nicht erreichbar - $(Curl-Error $result)" }
    return [int]($result.Output.Substring($result.Output.Length - 3))
}

function Read-Text([string]$File) {
    if (-not (Test-Path -LiteralPath $File)) { return "" }
    return [IO.File]::ReadAllText($File, $Utf8)
}

function Server-Json([string]$Path) {
    $file = Join-Path $Work "answer.json"
    $code = Server-Request $Path $file
    if ($code -ne 200) { Fail "Server antwortet auf $Path mit HTTP $code $(Read-Text $file)" }
    return (Read-Text $file | ConvertFrom-Json)
}

function Server-Error([string]$File) {
    $text = Read-Text $File
    try { return ($text | ConvertFrom-Json).error } catch { return $text }
}

# ---------------------------------------------------------------- OLED (FTP)

function Ftp-Url([string]$Path) {
    $segments = @($Path.Split("/") | Where-Object { $_ } | ForEach-Object { [Uri]::EscapeDataString($_) })
    $url = "ftp://$($script:Oled):$FtpPort/" + ($segments -join "/")
    if ($Path.EndsWith("/") -and $segments.Count -gt 0) { $url += "/" }
    return $url
}

function Ftp-Args {
    $arguments = @("-sS", "--connect-timeout", "8")
    if ($FtpUser) { $arguments += @("-u", "${FtpUser}:$FtpPassword") }
    return $arguments
}

function Ftp-List([string]$Folder) {
    $file = Join-Path $Work "list.txt"
    if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file }
    $result = Run-Curl ((Ftp-Args) + @("--list-only", "-o", $file, (Ftp-Url ($Folder.TrimEnd("/") + "/"))))
    if ($result.Exit -ne 0) { return $null }
    return @((Read-Text $file) -split "`r?`n" | ForEach-Object { $_.Trim().TrimEnd("/").Split("/")[-1] } | Where-Object { $_ -and $_ -ne "." -and $_ -ne ".." })
}

function Ftp-Get([string]$Path, [string]$OutFile) {
    return (Run-Curl ((Ftp-Args) + @("-o", $OutFile, (Ftp-Url $Path)))).Exit -eq 0
}

function Ftp-Put([string]$LocalFile, [string]$Path) {
    $result = Run-Curl ((Ftp-Args) + @("--ftp-create-dirs", "-T", $LocalFile, (Ftp-Url $Path)))
    if ($result.Exit -ne 0) { Fail "Hochladen nach $Path fehlgeschlagen - $(Curl-Error $result)" }
}

try {
    Say "Savekeeper OLED - Einrichtung vom PC" White

    # ------------------------------------------------------------ 1. server
    Step "1/6 Savekeeper-Server"
    if (-not $Server) { $Server = Ask "Adresse des Servers (z. B. http://192.168.1.20:8080)" }
    $Server = $Server.Trim().TrimEnd("/")
    if ($Server -notmatch '^https?://') { $Server = "http://" + $Server }
    if ($Server -notmatch '^http://') { Fail "Die OLED-App kann nur http://, kein https://." }
    $statusFile = Join-Path $Work "status.json"
    $code = Server-Request "/api/status" $statusFile
    if ($code -eq 401) {
        Warn "Der Server hat ein Passwort."
        if (-not $Password) {
            $secure = Read-Host "   Passwort (UNSS_PASSWORD oder WEB_PASSWORD)" -AsSecureString
            $Password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
        }
        $code = Server-Request "/api/status" $statusFile
    }
    if ($code -ne 200) { Fail "Server antwortet mit HTTP $code - Passwort oder Adresse pruefen." }
    $status = Read-Text $statusFile | ConvertFrom-Json
    Ok "Savekeeper $($status.version) erreichbar, letzte Sicherung: $(When $status.last_backup.finished)"
    $syncOn = [bool]$status.unss_enabled
    if ($syncOn) { Ok "Konsolenabgleich ist aktiv (UNSS_ENABLED=true)" }
    else { Warn "UNSS_ENABLED ist aus. Ohne UNSS_ENABLED=true im Container kann die OLED-App nichts abgleichen. Der JKSV-Weg geht trotzdem." }

    # ------------------------------------------------------------ 2. OLED
    Step "2/6 OLED per FTP"
    if (-not $Oled) { $Oled = Ask "IP-Adresse der OLED" }
    $Oled = $Oled.Trim()
    $root = Ftp-List "/"
    if ($null -eq $root) {
        $probe = Run-Curl ((Ftp-Args) + @("--list-only", (Ftp-Url "/")))
        Fail "FTP auf ${Oled}:$FtpPort nicht erreichbar - $(Curl-Error $probe). FTP-App auf der OLED offen?"
    }
    Ok "FTP auf ${Oled}:$FtpPort erreichbar"
    $old = @("", "", "", "")
    # Further persons as profil= lines from line 4 on. They stay as they are.
    $extra = @()
    $oldFile = Join-Path $Work "old-config.txt"
    if (Ftp-Get "/switch/Savekeeper/config.txt" $oldFile) {
        $lines = @((Read-Text $oldFile).TrimStart([char]0xFEFF) -split "`r?`n" | ForEach-Object { $_.Trim() })
        for ($i = 0; $i -lt [Math]::Min(4, $lines.Count); $i++) { $old[$i] = $lines[$i] }
        $extra = @($lines | Select-Object -Skip 3 | Where-Object { $_ -match '^profil\s*=' })
        if ($old[3] -match '^profil\s*=') { $old[3] = "" }
        Ok "Vorhandene config.txt gelesen: $($old[0]) / $($old[1]) / $($old[2])"
        if ($old[0] -and $old[0].TrimEnd("/") -ne $Server) { Warn "Dort stand bisher die Serveradresse $($old[0]) - wird ersetzt durch $Server" }
    } else {
        Say "   Noch keine config.txt auf der OLED."
    }
    if (-not $ProfileName) { $ProfileName = $old[1] }
    if (-not $UserId) { $UserId = $old[2] }
    if (-not $Password -and $old[3]) { $Password = $old[3] }

    # ------------------------------------------------------------ 3. game and user
    Step "3/6 Spiel und Benutzer-ID"
    $games = @((Server-Json "/api/games").games)
    $perUser = '^(lfs-save|save-lfs)'
    $set = $null
    $title = $null
    if (-not $Game -and -not $Yes) { $Game = Ask "Spiel fuer die JKSV-Kopie (Teil des Namens, leer = ueberspringen)" }
    if ($Game) {
        $needle = $Game.ToLower()
        $found = @($games | Where-Object {
            ($_.title_id -eq $needle -or ($_.name -and $_.name.ToLower().Contains($needle))) -and
            @($_.sets | Where-Object { $_.kind -match $perUser }).Count -gt 0
        })
        if ($found.Count -eq 0) { Fail "Kein Spiel mit Switch-2-Benutzerordner passt zu '$Game'." }
        $title = Pick "Welches Spiel?" $found { param($g) "$($g.name) ($($g.title_id))" }
        $set = @($title.sets | Where-Object { $_.kind -match $perUser } | Sort-Object { $_.kind -ne "lfs-save" })[0]
        Ok "$($title.name) ($($title.title_id)), letzte Sicherung: $(When $set.latest.captured_at)"
        Say "   Spielt gerade jemand auf der Switch 2? Erst im Spiel speichern und das Spiel ganz beenden."
        if (Agree "Jetzt eine neue Sicherung von der Switch 2 holen?") {
            $jobFile = Join-Path $Work "job.json"
            $code = Server-Request "/api/backup" $jobFile "POST"
            if ($code -ne 202) { Warn "Sicherung nicht gestartet: HTTP $code $(Server-Error $jobFile)" }
            else {
                $job = Read-Text $jobFile | ConvertFrom-Json
                Say "   Sicherung laeuft ..."
                $deadline = (Get-Date).AddMinutes(10)
                while ($job.state -eq "running" -and (Get-Date) -lt $deadline) {
                    Start-Sleep -Seconds 3
                    $job = Server-Json "/api/jobs/$($job.id)"
                }
                if ($job.state -eq "done") { Ok "Sicherung fertig: $($job.result.summary)" }
                else { Warn "Sicherung nicht fertig ($($job.state)): $($job.error) - es wird der letzte gesicherte Stand verwendet." }
            }
        }
        $versions = Server-Json ("/api/versions?set=" + [Uri]::EscapeDataString($set.key))
        $latest = @($versions.versions)[0]
        if (-not $latest) { Fail "Fuer $($title.name) gibt es noch keine Sicherung." }
        Ok "Neuester Switch-2-Stand: $(When $latest.captured_at) ($($latest.label))"
        $candidates = @($versions.set_users)
    } else {
        $candidates = @()
    }

    if ($UserId -and $UserId -match '^[0-9a-fA-F]{32}$') {
        $UserId = $UserId.ToLower()
        if ($candidates.Count -gt 0 -and $candidates -notcontains $UserId) {
            Warn "Die Benutzer-ID $UserId hat in diesem Spiel keinen Ordner."
            $UserId = ""
        } else {
            $UserId = Ask "Benutzer-ID" $UserId
        }
    } else { $UserId = "" }
    if (-not $UserId) {
        $anySet = @($games | ForEach-Object { $_.sets } | Where-Object { $_.kind -match $perUser }) | Select-Object -First 1
        if ($candidates.Count -eq 0 -and -not $title -and $anySet) {
            $candidates = @((Server-Json ("/api/versions?set=" + [Uri]::EscapeDataString($anySet.key))).users)
        }
        if ($candidates.Count -eq 0) { Fail "Der Server kennt keine Switch-2-Benutzerordner." }
        $changed = @{}
        if ($title) {
            foreach ($file in @((Server-Json "/api/versions/$($latest.id)/files").files)) {
                if ($file.state -ne "same") {
                    $owner = $file.path.Split("/")[0]
                    $changed[$owner] = 1 + [int]$changed[$owner]
                }
            }
        }
        Say "   Benutzerordner auf der Switch 2:"
        $UserId = Pick "Wessen Spielstand?" $candidates {
            param($u)
            if ($changed.ContainsKey($u)) { "$u  (zuletzt geaendert: $($changed[$u]) Dateien)" } else { $u }
        }
    }
    $UserId = $UserId.ToLower()
    if ($UserId -notmatch '^[0-9a-f]{32}$') { Fail "Benutzer-ID muss 32 Zeichen 0-9/a-f haben." }
    Ok "Benutzer-ID $UserId"

    # ------------------------------------------------------------ 4. app and config
    Step "4/6 App und config.txt auf die OLED"
    $ProfileName = Ask "Profilname auf der OLED (genau wie im Benutzermenue)" $ProfileName
    if (-not $ProfileName) { Fail "Ohne Profilnamen findet die App kein Konto." }
    $config = @($Server, $ProfileName, $UserId)
    if ($Password -or $extra.Count) { $config += $Password }
    $config += $extra
    $configFile = Join-Path $Work "config.txt"
    [IO.File]::WriteAllText($configFile, (($config -join "`n") + "`n"), $Utf8)
    if (-not $Nro) {
        # The browser may have saved it as "Savekeeper (1).nro": take the newest.
        foreach ($place in @($PSScriptRoot, (Get-Location).Path, (Join-Path $HOME "Downloads"))) {
            if (-not $place -or -not (Test-Path -LiteralPath $place)) { continue }
            $hit = Get-ChildItem -LiteralPath $place -Filter "Savekeeper*.nro" -File -ErrorAction SilentlyContinue |
                Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if ($hit) { $Nro = $hit.FullName; break }
        }
    }
    if ($Nro -and (Test-Path -LiteralPath $Nro)) {
        Ftp-Put $Nro "/switch/Savekeeper/Savekeeper.nro"
        Ok "Savekeeper.nro hochgeladen ($Nro)"
    } else {
        Warn "Savekeeper.nro nicht gefunden - neben das Skript legen oder -Nro angeben. Die vorhandene App bleibt."
    }
    Ftp-Put $configFile "/switch/Savekeeper/config.txt"
    Ok "config.txt hochgeladen: $Server / $ProfileName / $UserId$(if ($Password) { ' / (Passwort)' })$(if ($extra.Count) { " / $($extra.Count) weitere Profile" })"

    # ------------------------------------------------------------ 5. what the app will get
    Step "5/6 Was der Server der OLED-App anbietet"
    $offerFile = Join-Path $Work "offer.txt"
    $code = Server-Request ("/users/" + [Uri]::EscapeDataString($ProfileName) + "/keeper/" + $UserId) $offerFile "GET" @{ "X-Savekeeper" = "keeper-v1" }
    if ($code -eq 200) {
        $offered = @((Read-Text $offerFile) -split "`n" | Where-Object { $_ })
        $names = @{}
        foreach ($g in $games) { $names[$g.title_id] = $g.name }
        if ($offered.Count -eq 0) { Warn "Keine Spiele - fuer diese Benutzer-ID gibt es keinen eindeutigen Switch-2-Stand." }
        foreach ($id in $offered) { Say "   - $($names[$id]) ($id)" }
        if ($title -and $offered -notcontains $title.title_id) {
            Warn "$($title.name) ist nicht dabei (mehrdeutig oder schon anders verknuepft). Dafuer den JKSV-Weg nehmen."
        }
    } else {
        Warn "HTTP $code $(Server-Error $offerFile)"
    }

    # ------------------------------------------------------------ 6. JKSV copy
    Step "6/6 Switch-2-Stand als JKSV-Sicherung"
    if (-not $title) {
        Say "   Kein Spiel gewaehlt - uebersprungen."
    } elseif (Agree "Neuesten Switch-2-Stand von $($title.name) als JKSV-Sicherung auf die OLED legen?") {
        $zip = Join-Path $Work "save.zip"
        $code = Server-Request "/api/versions/$($latest.id)/zip" $zip
        if ($code -ne 200) { Fail "ZIP-Download fehlgeschlagen: HTTP $code" }
        $unpacked = Join-Path $Work "save"
        Expand-Archive -LiteralPath $zip -DestinationPath $unpacked -Force
        $source = Join-Path $unpacked $UserId
        if (-not (Test-Path -LiteralPath $source)) { Fail "Im Stand $($latest.label) gibt es keinen Ordner $UserId." }
        $files = @(Get-ChildItem -LiteralPath $source -Recurse -File)
        if ($files.Count -eq 0) { Fail "Der Ordner $UserId ist leer." }

        $folders = Ftp-List "/JKSV"
        if ($null -eq $folders -or $folders.Count -eq 0) {
            Fail "Auf der OLED gibt es noch keinen Ordner sdmc:/JKSV. JKSV einmal oeffnen und von $($title.name) eine Sicherung anlegen, dann das Skript nochmal starten."
        }
        $words = @(($title.name.ToLower() -split '[^\p{L}\p{Nd}]+') | Where-Object { $_.Length -ge 4 })
        $scored = @($folders | ForEach-Object {
            $folder = $_
            $lower = $folder.ToLower()
            $score = @($words | Where-Object { $lower.Contains($_) }).Count
            if ($lower.Contains($title.title_id)) { $score += 10 }
            [pscustomobject]@{ Name = $folder; Score = $score }
        } | Sort-Object Score -Descending)
        if ($scored[0].Score -ge 2 -and ($scored.Count -eq 1 -or $scored[1].Score -lt $scored[0].Score)) {
            $target = $scored[0].Name
            Ok "JKSV-Ordner: $target"
        } else {
            Say "   Welcher JKSV-Ordner gehoert zu $($title.name)?"
            $target = (Pick "JKSV-Ordner" $scored { param($f) $f.Name }).Name
        }
        $backup = "Switch2 " + ([DateTimeOffset]::Parse($latest.captured_at, [Globalization.CultureInfo]::InvariantCulture).ToLocalTime().ToString("yyyy-MM-dd HH-mm"))
        $base = (Get-Item -LiteralPath $source).FullName.TrimEnd("\", "/")
        $count = 0
        foreach ($file in $files) {
            $relative = $file.FullName.Substring($base.Length + 1).Replace("\", "/")
            Ftp-Put $file.FullName "/JKSV/$target/$backup/$relative"
            $count++
        }
        Ok "$count Dateien nach sdmc:/JKSV/$target/$backup/ kopiert"
        $jksvBackup = "$target/$backup"
    }

    Step "Fertig - jetzt auf der OLED"
    if ($title -and (Get-Variable jksvBackup -ErrorAction SilentlyContinue)) {
        Say "   Hat das Profil '$ProfileName' $($title.name) auf der OLED schon gespielt:" White
        Say "     1. JKSV oeffnen > Profil '$ProfileName' > $($title.name)"
        Say "     2. Zuerst eine neue Sicherung des OLED-Stands anlegen (Sicherheitskopie)."
        Say "     3. '$backup' waehlen > Wiederherstellen."
        Say "     4. Danach einmal Savekeeper OLED starten: es meldet 'Synchronisiert' und verknuepft beide Konsolen."
        Say "   Noch nie auf der OLED gespielt: einfach Savekeeper OLED starten, es uebernimmt den Stand selbst." White
    } else {
        Say "   Alle Spiele schliessen, Album oeffnen (oder R beim Spielstart halten) und Savekeeper OLED starten."
    }
    Say "   Meldet die App 'Netzwerkfehler 7' oder '28': der Router laesst die OLED nicht zum Server" Yellow
    Say "   ($Server). Dann eine Regel von der OLED-IP zum Server, Port $(([Uri]$Server).Port), erlauben." Yellow
}
catch {
    Write-Host ""
    Write-Host "Abbruch: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
finally {
    Remove-Item -LiteralPath $Work -Recurse -Force -ErrorAction SilentlyContinue
}
