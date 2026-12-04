"""The Terminal's bigger set: checks of how secure this laptop is, defense checks with how to fix what they find,
pentest-style looks at this laptop and your own home network, and more network and system commands.

Like the rest of the Terminal, every command here only looks. Each runs one fixed PowerShell script (sent encoded, so
nothing typed can be added to it) or a small Python function, and the few that take a word take only a checked name,
address or port. Scans that knock on ports only go to this laptop or addresses on your own private network, never to
someone else's machine on the internet; the web checks only read what any visitor to a public site sees.
"""
from __future__ import annotations

import base64
import concurrent.futures
import ipaddress
import re
import socket
import ssl
import subprocess
import time
from datetime import datetime, timezone

NO_WINDOW = 0x08000000
MAX_OUT = 14_000
HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
GROUPS = {
    "security": "How secure is this laptop?",
    "defense": "Defense: what to fix, and how",
    "pentest": "Pentest your own laptop and home network",
    "network": "Network",
    "system": "System and apps",
}


def _ps(script: str) -> tuple[str, str]:
    return ("ps", script)


# name -> (group, what it does, how it runs). "ps" scripts may use $arg, set from a checked word.
C: dict[str, tuple[str, str, tuple]] = {}


def add(group: str, rows: list[tuple[str, str, str]]) -> None:
    for name, about, script in rows:
        C[name] = (group, about, _ps(script))


# -- how secure is this laptop ---------------------------------------------------------------------
add("security", [
    ("secscore", "A quick security report card: firewall, antivirus, updates, encryption, sign-in, SMBv1, RDP",
     "$r=@(); $fw=Get-NetFirewallProfile; $r+=('Firewall: '+(($fw|%{$_.Name+'='+$_.Enabled}) -join ', '));"
     "try{$d=Get-MpComputerStatus -EA Stop; $r+=('Defender real-time: '+$d.RealTimeProtectionEnabled+', signatures '+$d.AntivirusSignatureAge+' days old')}catch{$r+='Defender: unreadable'};"
     "try{$h=(Get-HotFix|sort InstalledOn -Desc|select -First 1); $r+=('Last update installed: '+$h.InstalledOn)}catch{};"
     "try{$b=Get-BitLockerVolume -MountPoint C: -EA Stop; $r+=('BitLocker C: '+$b.ProtectionStatus)}catch{$r+='BitLocker: needs admin to read'};"
     "$r+=('UAC: '+((Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System).EnableLUA));"
     "$r+=('Remote Desktop: '+$(if((Get-ItemProperty 'HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server').fDenyTSConnections -eq 1){'off'}else{'ON'}));"
     "try{$s=Get-SmbServerConfiguration -EA Stop; $r+=('SMBv1 server: '+$s.EnableSMB1Protocol)}catch{};$r -join \"`n\""),
    ("firewall", "Windows Firewall on or off for each network type", "Get-NetFirewallProfile | ft Name,Enabled,DefaultInboundAction,DefaultOutboundAction -Auto | Out-String"),
    ("defender", "Microsoft Defender: real-time protection, signatures, last scan", "Get-MpComputerStatus | fl AMServiceEnabled,AntivirusEnabled,RealTimeProtectionEnabled,BehaviorMonitorEnabled,IoavProtectionEnabled,NISEnabled,AntivirusSignatureLastUpdated,AntivirusSignatureAge,QuickScanEndTime,FullScanEndTime | Out-String"),
    ("defender-prefs", "Defender settings: cloud protection, sample sending, PUA blocking, tamper protection", "Get-MpPreference | fl MAPSReporting,SubmitSamplesConsent,PUAProtection,DisableRealtimeMonitoring,EnableNetworkProtection,EnableControlledFolderAccess | Out-String; (Get-MpComputerStatus).IsTamperProtected"),
    ("defender-exclusions", "Folders and files Defender has been told to skip (malware likes to add itself here)", "$p=Get-MpPreference; 'Paths: '+(($p.ExclusionPath) -join ', '); 'Processes: '+(($p.ExclusionProcess) -join ', '); 'Extensions: '+(($p.ExclusionExtension) -join ', ')"),
    ("threats", "Threats Defender found recently", "Get-MpThreatDetection | sort InitialDetectionTime -Desc | select -First 15 InitialDetectionTime,ThreatID,ActionSuccess,Resources | fl | Out-String"),
    ("threat-names", "Names of the threats Defender knows it has seen here", "Get-MpThreat | ft ThreatName,SeverityID,IsActive,DidThreatExecute -Auto | Out-String"),
    ("updates", "The last 15 Windows updates installed", "Get-HotFix | sort InstalledOn -Desc | select -First 15 HotFixID,Description,InstalledOn | ft -Auto | Out-String"),
    ("update-age", "How many days since Windows last installed an update", "$h=Get-HotFix | ? InstalledOn | sort InstalledOn -Desc | select -First 1; 'Last: '+$h.InstalledOn+' ('+[int]((Get-Date)-$h.InstalledOn).TotalDays+' days ago)'"),
    ("bitlocker", "Is the drive encrypted? (needs the app run as admin to read)", "manage-bde -status C: 2>&1 | Out-String"),
    ("device-encryption", "Device encryption setting", "Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\BitLocker' -EA SilentlyContinue | fl | Out-String"),
    ("uac", "User Account Control level (asks before apps change things)", "Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System | fl EnableLUA,ConsentPromptBehaviorAdmin,PromptOnSecureDesktop | Out-String"),
    ("secureboot", "Secure Boot on or off", "try{'Secure Boot: '+(Confirm-SecureBootUEFI)}catch{'Secure Boot: '+$_.Exception.Message}"),
    ("tpm", "The security chip (TPM): present and ready?", "try{Get-Tpm | fl TpmPresent,TpmReady,TpmEnabled,ManufacturerVersion | Out-String}catch{'Needs admin to read the TPM.'}"),
    ("vbs", "Virtualization-based security and memory integrity", "Get-CimInstance -Namespace root\\Microsoft\\Windows\\DeviceGuard -ClassName Win32_DeviceGuard | fl VirtualizationBasedSecurityStatus,SecurityServicesRunning,SecurityServicesConfigured | Out-String"),
    ("memory-integrity", "Core isolation memory integrity (HVCI)", "(Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\DeviceGuard\\Scenarios\\HypervisorEnforcedCodeIntegrity' -EA SilentlyContinue).Enabled"),
    ("lsa-protection", "Is the sign-in process protected from password-stealing tools?", "(Get-ItemProperty HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Lsa).RunAsPPL"),
    ("credential-guard", "Credential Guard", "(Get-CimInstance -Namespace root\\Microsoft\\Windows\\DeviceGuard -ClassName Win32_DeviceGuard).SecurityServicesRunning -contains 1"),
    ("smartscreen", "SmartScreen (warns about unsafe downloads)", "Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Explorer -EA SilentlyContinue | fl SmartScreenEnabled | Out-String"),
    ("rdp", "Remote Desktop on or off, and whether it needs network sign-in", "$t=Get-ItemProperty 'HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server'; 'Remote Desktop: '+$(if($t.fDenyTSConnections -eq 1){'off'}else{'ON'}); 'Network Level Authentication: '+(Get-ItemProperty 'HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server\\WinStations\\RDP-Tcp').UserAuthentication"),
    ("remote-assistance", "Remote Assistance allowed?", "(Get-ItemProperty 'HKLM:\\System\\CurrentControlSet\\Control\\Remote Assistance').fAllowToGetHelp"),
    ("winrm", "Windows Remote Management service", "Get-Service WinRM | ft Name,Status,StartType -Auto | Out-String"),
    ("smb1", "Old, unsafe file sharing (SMBv1) on or off", "try{Get-SmbServerConfiguration | fl EnableSMB1Protocol,EnableSMB2Protocol,RequireSecuritySignature,EncryptData | Out-String}catch{'Needs admin.'}"),
    ("shares", "Folders this laptop shares on the network", "Get-SmbShare | ft Name,Path,Description -Auto | Out-String"),
    ("share-access", "Who can open each shared folder", "Get-SmbShare | ? Name -notmatch '\\$$' | %{ $_.Name; Get-SmbShareAccess $_.Name | ft AccountName,AccessRight -Auto | Out-String }"),
    ("guest", "Is the Guest account turned on?", "Get-LocalUser Guest | ft Name,Enabled -Auto | Out-String"),
    ("users", "Accounts on this laptop, and when each last signed in", "Get-LocalUser | ft Name,Enabled,LastLogon,PasswordRequired,PasswordLastSet -Auto | Out-String"),
    ("admins", "Who has administrator rights", "Get-LocalGroupMember Administrators | ft Name,ObjectClass,PrincipalSource -Auto | Out-String"),
    ("password-policy", "Password rules: length, age, lockout", "net accounts | Out-String"),
    ("autologon", "Does Windows sign in by itself without a password?", "$w=Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon'; 'AutoAdminLogon: '+$w.AutoAdminLogon; 'Stored password present: '+[bool]$w.DefaultPassword"),
    ("screen-lock", "Does the screen lock after a while?", "Get-ItemProperty 'HKCU:\\Control Panel\\Desktop' | fl ScreenSaveActive,ScreenSaverIsSecure,ScreenSaveTimeOut | Out-String"),
    ("hello", "Windows Hello / PIN set up?", "Test-Path \"$env:windir\\ServiceProfiles\\LocalService\\AppData\\Local\\Microsoft\\Ngc\""),
    ("audit-policy", "What Windows records about sign-ins and changes (needs admin)", "auditpol /get /category:* 2>&1 | Out-String"),
    ("powershell-policy", "PowerShell script rules", "Get-ExecutionPolicy -List | ft -Auto | Out-String"),
    ("ps-logging", "Is PowerShell activity being logged?", "Get-ItemProperty HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\PowerShell\\* -EA SilentlyContinue | fl | Out-String; 'Empty means not set.'"),
    ("ps2", "Old PowerShell 2.0 (can bypass logging) installed?", "Get-WindowsOptionalFeature -Online -FeatureName MicrosoftWindowsPowerShellV2Root -EA SilentlyContinue | ft FeatureName,State -Auto | Out-String"),
    ("autoplay", "AutoPlay for USB sticks and discs", "Get-ItemProperty HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\AutoplayHandlers -EA SilentlyContinue | fl DisableAutoplay | Out-String"),
    ("usb-history", "USB storage devices that have been plugged in", "Get-ItemProperty HKLM:\\SYSTEM\\CurrentControlSet\\Enum\\USBSTOR\\*\\* -EA SilentlyContinue | select -First 25 FriendlyName | ft -Auto | Out-String"),
    ("wifi-profiles", "Wi-Fi networks this laptop remembers", "netsh wlan show profiles | Out-String"),
    ("wifi-security", "How the current Wi-Fi is protected (WPA2/WPA3 or open)", "netsh wlan show interfaces | Select-String 'SSID|Authentication|Cipher|Radio' | Out-String"),
    ("open-wifi", "Remembered Wi-Fi networks with no password (risky to auto-join)", "(netsh wlan show profiles) -match ':\\s' | %{($_ -split ':\\s*',2)[1].Trim()} | %{ $p=netsh wlan show profile name=\"$_\"; if($p -match 'Authentication\\s*:\\s*Open'){$_} }"),
    ("browser-versions", "Edge and Chrome versions (old browsers are the main way in)", "foreach($p in \"${env:ProgramFiles(x86)}\\Microsoft\\Edge\\Application\\msedge.exe\",\"$env:ProgramFiles\\Google\\Chrome\\Application\\chrome.exe\"){if(Test-Path $p){(Get-Item $p).VersionInfo | select ProductName,ProductVersion | ft -HideTableHeaders | Out-String}}"),
    ("old-software", "Programs not updated in over two years", "$c=(Get-Date).AddYears(-2); Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*,HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* | ? {$_.DisplayName -and $_.InstallDate -and ([datetime]::ParseExact($_.InstallDate,'yyyyMMdd',$null) -lt $c)} | sort InstallDate | select -First 40 DisplayName,DisplayVersion,InstallDate | ft -Auto | Out-String"),
    ("java", "Is Java installed? (old versions are often attacked)", "Get-Command java -EA SilentlyContinue | %{ & $_.Source -version 2>&1 | Out-String }; if(-not (Get-Command java -EA SilentlyContinue)){'No Java on the path.'}"),
    ("certs-root", "Root certificates added by something other than Windows (could intercept HTTPS)", "Get-ChildItem Cert:\\LocalMachine\\Root | ? {$_.Issuer -notmatch 'Microsoft|DigiCert|VeriSign|GlobalSign|Entrust|Sectigo|Comodo|GoDaddy|Starfield|Baltimore|ISRG|Thawte|QuoVadis|Certum|IdenTrust|USERTrust|AAA|Amazon|Google|Apple|Symantec|SSL.com|Buypass|Actalis|T-TeleSec|D-TRUST|Hongkong|SECOM|Izenpe|Atos|HARICA|SwissSign|Starfield|AffirmTrust|Network Solutions|emSign|Trustwave|XRamp|Go Daddy|Cisco|COMODO|Unizeto|Chambers|Autoridad|NetLock|Microsec'} | ft Subject,NotAfter -Auto | Out-String; 'Empty means only well-known ones.'"),
    ("certs-user", "Certificates in your own store", "Get-ChildItem Cert:\\CurrentUser\\Root | measure | %{'Your root certificates: '+$_.Count}; Get-ChildItem Cert:\\CurrentUser\\My | ft Subject,NotAfter -Auto | Out-String"),
    ("hosts-file", "The hosts file (malware edits it to send sites elsewhere)", "Get-Content $env:windir\\System32\\drivers\\etc\\hosts | ? {$_ -notmatch '^\\s*#' -and $_.Trim()} | Out-String; 'Only comments means nothing redirected.'"),
    ("proxy", "Is web traffic being sent through a proxy?", "Get-ItemProperty 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings' | fl ProxyEnable,ProxyServer,AutoConfigURL | Out-String; netsh winhttp show proxy | Out-String"),
    ("dns-servers", "Which DNS servers this laptop asks (a changed one can redirect sites)", "Get-DnsClientServerAddress -AddressFamily IPv4 | ? ServerAddresses | ft InterfaceAlias,ServerAddresses -Auto | Out-String"),
    ("lockout", "Account lockout after wrong passwords", "net accounts | Select-String 'lockout' | Out-String"),
    ("bios", "BIOS version and date (old firmware can have holes)", "Get-CimInstance Win32_BIOS | fl Manufacturer,SMBIOSBIOSVersion,ReleaseDate | Out-String"),
    ("drivers-unsigned", "Drivers that aren't signed", "Get-CimInstance Win32_PnPSignedDriver | ? {-not $_.IsSigned -and $_.DeviceName} | select -First 30 DeviceName,DriverVersion | ft -Auto | Out-String; 'Empty means all signed.'"),
    ("telemetry", "How much Windows sends to Microsoft", "(Get-ItemProperty HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\DataCollection -EA SilentlyContinue).AllowTelemetry; 'Empty means the default.'"),
    ("location", "Is location access on?", "(Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\location).Value"),
    ("camera-apps", "Apps that used the camera", "Get-ChildItem HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\webcam -Recurse -EA SilentlyContinue | %{ $p=Get-ItemProperty $_.PSPath; if($p.LastUsedTimeStop){ $_.PSChildName.Replace('#','\\')+'  last '+[datetime]::FromFileTime($p.LastUsedTimeStop) } } | select -Last 20"),
    ("mic-apps", "Apps that used the microphone", "Get-ChildItem HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\microphone -Recurse -EA SilentlyContinue | %{ $p=Get-ItemProperty $_.PSPath; if($p.LastUsedTimeStop){ $_.PSChildName.Replace('#','\\')+'  last '+[datetime]::FromFileTime($p.LastUsedTimeStop) } } | select -Last 20"),
    ("spectre", "Processor attack mitigations Windows has on", "Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Memory Management' | fl FeatureSettingsOverride,FeatureSettingsOverrideMask | Out-String; 'Empty means Windows defaults (on).'"),
    ("exploit-protection", "System exploit protection (DEP, ASLR, CFG)", "Get-ProcessMitigation -System | fl DEP,ASLR,CFG | Out-String"),
    ("asr-rules", "Defender attack surface reduction rules", "$p=Get-MpPreference; if($p.AttackSurfaceReductionRules_Ids){for($i=0;$i -lt $p.AttackSurfaceReductionRules_Ids.Count;$i++){$p.AttackSurfaceReductionRules_Ids[$i]+' = '+$p.AttackSurfaceReductionRules_Actions[$i]}}else{'None set (that is the default at home).'}"),
    ("controlled-folders", "Ransomware protection (controlled folder access)", "(Get-MpPreference).EnableControlledFolderAccess"),
    ("network-protection", "Defender network protection (blocks bad sites for all apps)", "(Get-MpPreference).EnableNetworkProtection"),
    ("llmnr", "LLMNR name lookups (attackers on the same Wi-Fi abuse these)", "(Get-ItemProperty 'HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows NT\\DNSClient' -EA SilentlyContinue).EnableMulticast; 'Empty means on (the default).'"),
    ("netbios", "NetBIOS over TCP/IP on each network adapter", "Get-CimInstance Win32_NetworkAdapterConfiguration -Filter IPEnabled=true | ft Description,TcpipNetbiosOptions -Auto | Out-String; '0 default, 1 on, 2 off'"),
    ("wpad", "Automatic proxy discovery (WPAD)", "Get-Service WinHttpAutoProxySvc -EA SilentlyContinue | ft Name,Status,StartType -Auto | Out-String"),
    ("ntlm", "Which old sign-in protocols are allowed", "Get-ItemProperty HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Lsa | fl LmCompatibilityLevel,NoLMHash,RestrictAnonymous | Out-String"),
    ("cached-logons", "How many past sign-ins are kept for when offline", "(Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon').CachedLogonsCount"),
    ("wdigest", "Are passwords kept readable in memory? (WDigest)", "(Get-ItemProperty HKLM:\\SYSTEM\\CurrentControlSet\\Control\\SecurityProviders\\WDigest -EA SilentlyContinue).UseLogonCredential; 'Empty or 0 is good.'"),
    ("windows-version", "Windows version and whether it still gets updates", "$v=Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion'; $v.ProductName+' '+$v.DisplayVersion+' build '+$v.CurrentBuild+'.'+$v.UBR"),
])

# -- defense: each check says what's wrong and how to fix it ----------------------------------------
add("defense", [
    ("harden-check", "Run the main defense checks and list what to fix",
     "$f=@(); if((Get-NetFirewallProfile|?{-not $_.Enabled})){$f+='Turn the firewall on: Windows Security > Firewall & network protection.'};"
     "try{$d=Get-MpComputerStatus -EA Stop; if(-not $d.RealTimeProtectionEnabled){$f+='Turn on Defender real-time protection: Windows Security > Virus & threat protection.'}; if($d.AntivirusSignatureAge -gt 3){$f+='Update Defender: Virus & threat protection > Protection updates.'}}catch{};"
     "if((Get-ItemProperty 'HKLM:\\System\\CurrentControlSet\\Control\\Terminal Server').fDenyTSConnections -ne 1){$f+='Remote Desktop is on. If you do not use it: Settings > System > Remote Desktop > Off.'};"
     "if((Get-LocalUser Guest -EA SilentlyContinue).Enabled){$f+='The Guest account is on. Turn it off in Computer Management > Local Users.'};"
     "try{if((Get-SmbServerConfiguration -EA Stop).EnableSMB1Protocol){$f+='SMBv1 is on. Turn it off: Windows Features > SMB 1.0 > untick.'}}catch{};"
     "$h=Get-HotFix|?InstalledOn|sort InstalledOn -Desc|select -First 1; if($h -and ((Get-Date)-$h.InstalledOn).TotalDays -gt 45){$f+='No update for over 45 days: Settings > Windows Update > Check for updates.'};"
     "if((Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System).EnableLUA -ne 1){$f+='User Account Control is off. Turn it back on in Control Panel > User Accounts.'};"
     "if(-not $f){'Nothing obvious to fix. Nice.'}else{$f -join \"`n\"}"),
    ("startup", "Programs that start by themselves when you sign in", "Get-CimInstance Win32_StartupCommand | ft Name,Command,Location -Auto -Wrap | Out-String"),
    ("startup-folders", "Files in the Startup folders", "Get-ChildItem \"$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\",\"$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\StartUp\" -EA SilentlyContinue | ft Name,LastWriteTime -Auto | Out-String"),
    ("run-keys", "Registry Run keys (a favorite place for malware to start itself)", "foreach($k in 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run','HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run','HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Run','HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\RunOnce','HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\RunOnce'){\"== $k\"; Get-ItemProperty $k -EA SilentlyContinue | select * -Exclude PS* | fl | Out-String}"),
    ("tasks-nonms", "Scheduled tasks not made by Microsoft", "Get-ScheduledTask | ? {$_.TaskPath -notmatch '^\\\\Microsoft\\\\' -and $_.State -ne 'Disabled'} | ft TaskName,TaskPath,State -Auto | Out-String"),
    ("tasks-actions", "What the non-Microsoft scheduled tasks actually run", "Get-ScheduledTask | ? {$_.TaskPath -notmatch '^\\\\Microsoft\\\\'} | %{ $_.TaskName+' -> '+(($_.Actions|%{$_.Execute+' '+$_.Arguments}) -join '; ') }"),
    ("services-nonms", "Running services not made by Microsoft", "Get-CimInstance Win32_Service -Filter \"State='Running'\" | ? {$_.PathName -notmatch '\\\\Windows\\\\'} | ft Name,DisplayName,PathName -Auto -Wrap | Out-String"),
    ("services-unquoted", "Services with unquoted paths that contain spaces (a known way to escalate)", "Get-CimInstance Win32_Service | ? {$_.PathName -and $_.PathName -notmatch '^\"' -and $_.PathName -match '^[^\"]+\\s[^\"]*\\.exe'} | ft Name,PathName -Auto -Wrap | Out-String; 'Empty is good.'"),
    ("wmi-persistence", "WMI event subscriptions (hidden way to run things)", "Get-CimInstance -Namespace root\\subscription -ClassName __EventFilter -EA SilentlyContinue | ft Name,Query -Auto -Wrap | Out-String; Get-CimInstance -Namespace root\\subscription -ClassName CommandLineEventConsumer -EA SilentlyContinue | ft Name,CommandLineTemplate -Auto -Wrap | Out-String; 'Empty is normal.'"),
    ("browser-extensions", "Extensions in Edge and Chrome", "foreach($d in \"$env:LOCALAPPDATA\\Microsoft\\Edge\\User Data\\Default\\Extensions\",\"$env:LOCALAPPDATA\\Google\\Chrome\\User Data\\Default\\Extensions\"){if(Test-Path $d){\"== $d\"; Get-ChildItem $d -Directory | %{ $m=Get-ChildItem $_.FullName -Recurse -Filter manifest.json -EA SilentlyContinue | select -First 1; if($m){$j=Get-Content $m.FullName -Raw | ConvertFrom-Json; $_.Name+'  '+$j.name+' '+$j.version} } }}"),
    ("suspicious-procs", "Programs running from Temp, Downloads or AppData (worth a look)", "Get-Process | ? {$_.Path -match '\\\\Temp\\\\|\\\\Downloads\\\\|\\\\AppData\\\\Local\\\\Temp'} | ft Name,Id,Path -Auto -Wrap | Out-String; 'Empty is good.'"),
    ("unsigned-procs", "Running programs without a valid signature", "Get-Process | ? Path | select -Unique Path | %{ $s=Get-AuthenticodeSignature $_.Path; if($s.Status -ne 'Valid'){ $s.Status.ToString()+'  '+$_.Path } } | select -First 40"),
    ("proc-network", "Which programs have network connections open", "Get-NetTCPConnection -State Established | ? RemoteAddress -notmatch '^(127\\.|::1)' | %{ $p=Get-Process -Id $_.OwningProcess -EA SilentlyContinue; [pscustomobject]@{Program=$p.Name;Remote=$_.RemoteAddress+':'+$_.RemotePort} } | sort Program | ft -Auto | Out-String"),
    ("listening", "Programs waiting for connections from outside (open ports)", "Get-NetTCPConnection -State Listen | ? LocalAddress -notmatch '^(127\\.|::1)' | %{ $p=Get-Process -Id $_.OwningProcess -EA SilentlyContinue; [pscustomobject]@{Port=$_.LocalPort;Address=$_.LocalAddress;Program=$p.Name} } | sort Port | ft -Auto | Out-String"),
    ("listening-udp", "UDP ports open to the network", "Get-NetUDPEndpoint | ? LocalAddress -notmatch '^(127\\.|::1)' | %{ $p=Get-Process -Id $_.OwningProcess -EA SilentlyContinue; [pscustomobject]@{Port=$_.LocalPort;Address=$_.LocalAddress;Program=$p.Name} } | sort Port -Unique | ft -Auto | Out-String"),
    ("fw-allow-in", "Firewall rules that let things in", "Get-NetFirewallRule -Direction Inbound -Action Allow -Enabled True | select -First 60 DisplayName,Profile | ft -Auto | Out-String"),
    ("fw-allow-any", "Inbound allow rules open to every address (the riskiest kind)", "Get-NetFirewallRule -Direction Inbound -Action Allow -Enabled True | ? {($_ | Get-NetFirewallAddressFilter).RemoteAddress -contains 'Any' -and $_.Profile -match 'Public|Any'} | select -First 40 DisplayName,Profile | ft -Auto | Out-String"),
    ("fw-block", "Firewall rules that block things", "Get-NetFirewallRule -Action Block -Enabled True | select -First 40 DisplayName,Direction | ft -Auto | Out-String"),
    ("fw-log", "Is the firewall keeping a log of blocked connections?", "Get-NetFirewallProfile | ft Name,LogBlocked,LogAllowed,LogFileName -Auto | Out-String"),
    ("recent-installs", "Programs installed in the last 30 days", "$c=(Get-Date).AddDays(-30).ToString('yyyyMMdd'); Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*,HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*,HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* | ? {$_.DisplayName -and $_.InstallDate -ge $c} | ft DisplayName,DisplayVersion,InstallDate -Auto | Out-String"),
    ("new-exes", "Program files that appeared in Downloads, Desktop, AppData or Temp in the last 7 days", "$c=(Get-Date).AddDays(-7); $x='.exe','.scr','.bat','.ps1','.vbs','.msi','.cmd','.hta'; @(Get-ChildItem \"$env:USERPROFILE\\Downloads\",\"$env:USERPROFILE\\Desktop\" -Recurse -Depth 2 -File -EA SilentlyContinue) + @(Get-ChildItem \"$env:APPDATA\",\"$env:LOCALAPPDATA\\Temp\" -Recurse -Depth 1 -File -EA SilentlyContinue) | ? {$_.LastWriteTime -gt $c -and $x -contains $_.Extension -and $_.FullName -notmatch 'node_modules|\\\\claude\\\\'} | sort LastWriteTime -Desc | select -First 40 LastWriteTime,FullName | ft -Auto -Wrap | Out-String; 'Only things you meant to get should be here.'"),
    ("signins", "Recent sign-ins to this laptop (needs admin)", "Get-WinEvent -FilterHashtable @{LogName='Security';Id=4624} -MaxEvents 15 -EA Stop | %{ $_.TimeCreated.ToString('g')+'  type '+$_.Properties[8].Value+'  '+$_.Properties[5].Value } 2>&1 | Out-String"),
    ("failed-signins", "Failed sign-in attempts (needs admin)", "Get-WinEvent -FilterHashtable @{LogName='Security';Id=4625} -MaxEvents 20 -EA Stop | %{ $_.TimeCreated.ToString('g')+'  '+$_.Properties[5].Value+' from '+$_.Properties[19].Value } 2>&1 | Out-String"),
    ("new-accounts", "Accounts created recently (needs admin)", "Get-WinEvent -FilterHashtable @{LogName='Security';Id=4720} -MaxEvents 10 -EA Stop | %{ $_.TimeCreated.ToString('g')+'  '+$_.Properties[0].Value } 2>&1 | Out-String"),
    ("defender-events", "Defender's latest warnings and actions", "Get-WinEvent -LogName 'Microsoft-Windows-Windows Defender/Operational' -MaxEvents 20 | ? {$_.Id -in 1006,1007,1008,1015,1116,1117,1118,1119,5001,5007} | ft TimeCreated,Id,Message -Auto -Wrap | Out-String"),
    ("defender-changes", "Changes to Defender's settings (event 5007)", "Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-Windows Defender/Operational';Id=5007} -MaxEvents 10 -EA SilentlyContinue | ft TimeCreated,Message -Wrap | Out-String"),
    ("ps-history", "Your recent PowerShell commands (check nothing odd ran)", "$p=(Get-PSReadLineOption).HistorySavePath; if(Test-Path $p){Get-Content $p -Tail 30}else{'No history file.'}"),
    ("errors-system", "The latest serious system errors", "Get-WinEvent -FilterHashtable @{LogName='System';Level=1,2} -MaxEvents 15 | ft TimeCreated,ProviderName,Id -Auto | Out-String"),
    ("service-installs", "Services installed recently (event 7045)", "Get-WinEvent -FilterHashtable @{LogName='System';Id=7045} -MaxEvents 15 -EA SilentlyContinue | %{ $_.TimeCreated.ToString('g')+'  '+$_.Properties[0].Value+'  '+$_.Properties[1].Value }"),
    ("cleared-logs", "Were any event logs wiped? (event 104/1102)", "Get-WinEvent -FilterHashtable @{LogName='System';Id=104} -MaxEvents 5 -EA SilentlyContinue | ft TimeCreated,Message -Wrap | Out-String; 'Empty is good.'"),
    ("firewall-changes", "Recent firewall rule changes", "Get-WinEvent -LogName 'Microsoft-Windows-Windows Firewall With Advanced Security/Firewall' -MaxEvents 15 -EA SilentlyContinue | ft TimeCreated,Id,Message -Wrap | Out-String"),
    ("backup", "Is File History or a restore point set up?", "try{Get-ComputerRestorePoint | select -Last 5 | ft CreationTime,Description -Auto | Out-String}catch{'Restore points need admin to read.'}; 'File History config: '+(Test-Path \"$env:LOCALAPPDATA\\Microsoft\\Windows\\FileHistory\\Configuration\")"),
    ("onedrive-backup", "Is OneDrive running and backing up?", "Get-Process OneDrive -EA SilentlyContinue | ft Name,Id -Auto | Out-String; if(-not (Get-Process OneDrive -EA SilentlyContinue)){'OneDrive is not running.'}"),
    ("dns-cache", "Names this laptop looked up recently (spot odd domains)", "Get-DnsClientCache | select -First 60 Entry,Data | ft -Auto | Out-String"),
    ("arp-check", "Devices your laptop has talked to on the home network (spot a stranger)", "Get-NetNeighbor -AddressFamily IPv4 | ? State -ne 'Unreachable' | ft IPAddress,LinkLayerAddress,State,InterfaceAlias -Auto | Out-String"),
    ("gateway-mac", "Your router's hardware address (if it changes, someone may be pretending to be it)", "$g=(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | sort RouteMetric | select -First 1).NextHop; 'Router '+$g+' = '+(Get-NetNeighbor -IPAddress $g -EA SilentlyContinue).LinkLayerAddress"),
    ("sensitive-files", "Files in your folders whose names suggest passwords or keys", "Get-ChildItem $env:USERPROFILE\\Documents,$env:USERPROFILE\\Desktop,$env:USERPROFILE\\Downloads -Recurse -Depth 4 -Include *password*,*passwd*,*.kdbx,*.pem,*.key,*.pfx,*.p12,id_rsa*,*.ovpn,*secret*,*.env -EA SilentlyContinue | ? FullName -notmatch 'node_modules|\\\\.venv\\\\|site-packages|\\\\dist\\\\' | select -First 40 FullName,Length | ft -Auto -Wrap | Out-String; 'Move these somewhere safe or into a password manager.'"),
    ("ssh-keys", "SSH keys on this laptop and whether they have passphrases", "Get-ChildItem $env:USERPROFILE\\.ssh -EA SilentlyContinue | ft Name,Length,LastWriteTime -Auto | Out-String; Get-ChildItem $env:USERPROFILE\\.ssh -Filter id_* -EA SilentlyContinue | ? Extension -ne '.pub' | %{ $_.Name+': '+$(if((Get-Content $_.FullName -Raw) -match 'ENCRYPTED|aes'){'has a passphrase'}else{'NO passphrase (or new format: check)'}) }"),
    ("open-shares-perm", "Shared folders anyone on the network can write to", "Get-SmbShare | ? Name -notmatch '\\$$' | %{ $s=$_; Get-SmbShareAccess $s.Name | ? {$_.AccountName -match 'Everyone|Guest' -and $_.AccessRight -match 'Full|Change'} | %{ $s.Name+': '+$_.AccountName+' '+$_.AccessRight } }; 'Empty is good.'"),
    ("writable-path", "Folders in PATH that ordinary users can change (a way to hijack programs)", "$env:Path -split ';' | ? {$_ -and (Test-Path $_)} | %{ $a=(Get-Acl $_).Access | ? {$_.IdentityReference -match 'Users|Everyone|Authenticated' -and $_.FileSystemRights -match 'Write|Modify|FullControl' -and $_.AccessControlType -eq 'Allow'}; if($a){$_} }; 'Your own user folders here are normal.'"),
    ("defender-scan-age", "How long since Defender's last scans", "$d=Get-MpComputerStatus; 'Quick scan: '+$d.QuickScanAge+' days ago'; 'Full scan: '+$d.FullScanAge+' days ago'"),
    ("fix-tips", "Plain steps to make this laptop harder to break into", "@('1. Keep Windows, Edge/Chrome and apps updated (Settings > Windows Update).','2. Keep the firewall and Defender real-time protection on.','3. Use a password manager and a different password for every site.','4. Turn on two-step sign-in for Google, Microsoft and your bank.','5. Turn off Remote Desktop and SMBv1 if you do not use them.','6. Turn on BitLocker/device encryption so a stolen laptop stays locked.','7. Do not run programs from Downloads you did not mean to get.','8. Lock the screen when you walk away (Windows+L).','9. Back up with OneDrive or File History.','10. Run harden-check now and then.') -join \"`n\""),
])

# -- network --------------------------------------------------------------------------------------
add("network", [
    ("ipconfig", "Every network adapter and its addresses", "ipconfig /all | Out-String"),
    ("public-ip", "Your address as the internet sees it", "(Invoke-RestMethod https://api.ipify.org -TimeoutSec 8)"),
    ("routes", "Where network traffic goes (routing table)", "Get-NetRoute -AddressFamily IPv4 | ? DestinationPrefix -ne '255.255.255.255/32' | ft DestinationPrefix,NextHop,InterfaceAlias,RouteMetric -Auto | Out-String"),
    ("gateway", "Your router's address", "(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | sort RouteMetric | select -First 1).NextHop"),
    ("connections", "Every open network connection", "Get-NetTCPConnection -State Established | select -First 60 LocalPort,RemoteAddress,RemotePort,OwningProcess | ft -Auto | Out-String"),
    ("adapters", "Network adapters and their speed", "Get-NetAdapter | ft Name,InterfaceDescription,Status,LinkSpeed,MacAddress -Auto | Out-String"),
    ("wifi", "The Wi-Fi you're on: name, signal, speed", "netsh wlan show interfaces | Out-String"),
    ("wifi-nearby", "Wi-Fi networks nearby", "netsh wlan show networks mode=bssid | Out-String"),
    ("wifi-report", "Where to find Windows' Wi-Fi report", "'Run as admin: netsh wlan show wlanreport'"),
    ("traceroute", "traceroute <name>: the path to a site, hop by hop", "tracert -d -h 20 -w 800 $arg | Out-String"),
    ("dns", "dns <name>: look up a name's addresses", "Resolve-DnsName $arg -EA Stop | ft Name,Type,IPAddress,NameHost -Auto | Out-String"),
    ("dns-mx", "dns-mx <domain>: its mail servers", "Resolve-DnsName $arg -Type MX -EA Stop | ft NameExchange,Preference -Auto | Out-String"),
    ("dns-txt", "dns-txt <domain>: its text records (SPF, verification)", "Resolve-DnsName $arg -Type TXT -EA Stop | %{ $_.Strings -join '' }"),
    ("dns-ns", "dns-ns <domain>: its name servers", "Resolve-DnsName $arg -Type NS -EA Stop | ft NameHost -Auto | Out-String"),
    ("reverse-dns", "reverse-dns <address>: the name behind an address", "Resolve-DnsName $arg -Type PTR -EA Stop | ft NameHost -Auto | Out-String"),
    ("flush-dns-info", "How to clear the DNS cache yourself", "'In a terminal: ipconfig /flushdns  (this Terminal only looks, so it will not do it for you)'"),
    ("speed-latency", "How fast common sites answer", "foreach($h in 'google.com','cloudflare.com','microsoft.com'){ $t=Test-Connection $h -Count 3 -EA SilentlyContinue; if($t){$h+': '+[int]($t|measure ResponseTime -Average).Average+' ms'}else{$h+': no answer'} }"),
    ("tailscale", "Tailscale's status, if it's installed", "$t=\"$env:ProgramFiles\\Tailscale\\tailscale.exe\"; if(Test-Path $t){& $t status 2>&1 | Out-String}else{'Tailscale is not installed.'}"),
    ("vpn", "VPN connections set up on this laptop", "Get-VpnConnection -EA SilentlyContinue | ft Name,ServerAddress,ConnectionStatus -Auto | Out-String; 'Empty means none.'"),
    ("hotspot", "Is the mobile hotspot on?", "netsh wlan show hostednetwork | Out-String"),
    ("bluetooth", "Bluetooth devices paired", "Get-PnpDevice -Class Bluetooth -EA SilentlyContinue | ? FriendlyName | ft FriendlyName,Status -Auto | Out-String"),
    ("net-usage", "Bytes sent and received on each adapter", "Get-NetAdapterStatistics | ft Name,ReceivedBytes,SentBytes -Auto | Out-String"),
    ("mtu", "Network packet size on each adapter", "Get-NetIPInterface -AddressFamily IPv4 | ft InterfaceAlias,NlMtu,ConnectionState -Auto | Out-String"),
    ("ipv6", "IPv6 addresses", "Get-NetIPAddress -AddressFamily IPv6 | ? PrefixOrigin -ne 'WellKnown' | ft InterfaceAlias,IPAddress -Auto | Out-String"),
    ("port-check", "port-check <name> <port>: can the laptop reach that port?", "$h,$p=$arg -split ' '; Test-NetConnection $h -Port $p -WarningAction SilentlyContinue | fl ComputerName,RemoteAddress,RemotePort,TcpTestSucceeded | Out-String"),
])

# -- system and apps ------------------------------------------------------------------------------
add("system", [
    ("installed", "Programs installed", "Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*,HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*,HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* | ? DisplayName | sort DisplayName -Unique | ft DisplayName,DisplayVersion -Auto | Out-String"),
    ("store-apps", "Microsoft Store apps", "Get-AppxPackage | ? {-not $_.IsFramework -and $_.SignatureKind -eq 'Store'} | sort Name | select -First 80 Name,Version | ft -Auto | Out-String"),
    ("services", "Services that are running", "Get-Service | ? Status -eq Running | sort DisplayName | ft Name,DisplayName -Auto | Out-String"),
    ("drivers", "Drivers loaded", "Get-CimInstance Win32_SystemDriver -Filter \"State='Running'\" | select -First 80 Name,DisplayName | ft -Auto | Out-String"),
    ("devices-problem", "Devices with a problem", "Get-PnpDevice | ? Status -ne 'OK' | ft FriendlyName,Class,Status -Auto | Out-String; 'Empty means all fine.'"),
    ("hardware", "Processor, memory sticks, graphics and drives", "Get-CimInstance Win32_Processor | fl Name,NumberOfCores,NumberOfLogicalProcessors | Out-String; Get-CimInstance Win32_PhysicalMemory | ft Manufacturer,Capacity,Speed -Auto | Out-String; Get-CimInstance Win32_VideoController | ft Name,DriverVersion -Auto | Out-String; Get-PhysicalDisk | ft FriendlyName,MediaType,Size,HealthStatus -Auto | Out-String"),
    ("disk-health", "Drive health", "Get-PhysicalDisk | ft FriendlyName,HealthStatus,OperationalStatus -Auto | Out-String; Get-PhysicalDisk | Get-StorageReliabilityCounter -EA SilentlyContinue | ft Wear,Temperature,ReadErrorsTotal,PowerOnHours -Auto | Out-String"),
    ("big-folders", "The biggest of your main folders (Documents, Downloads, Desktop, Pictures, Videos, Music)", "'Documents','Downloads','Desktop','Pictures','Videos','Music','OneDrive' | %{ $p=Join-Path $env:USERPROFILE $_; if(Test-Path $p){ $s=(Get-ChildItem $p -Recurse -File -Depth 6 -EA SilentlyContinue | measure Length -Sum).Sum; [pscustomobject]@{Folder=$_;GB=[math]::Round($s/1GB,2)} } } | sort GB -Desc | ft -Auto | Out-String"),
    ("big-files", "The 20 biggest files in your main folders", "Get-ChildItem (('Documents','Downloads','Desktop','Pictures','Videos','Music') | %{ Join-Path $env:USERPROFILE $_ } | ? {Test-Path $_}) -Recurse -File -Depth 5 -EA SilentlyContinue | sort Length -Desc | select -First 20 @{n='GB';e={[math]::Round($_.Length/1GB,2)}},FullName | ft -Auto -Wrap | Out-String"),
    ("temp-size", "How much space temporary files take", "'{0:N2} GB' -f ((Get-ChildItem $env:TEMP -Recurse -File -EA SilentlyContinue | measure Length -Sum).Sum/1GB)"),
    ("recycle-bin", "How much is in the Recycle Bin", "$s=(New-Object -ComObject Shell.Application).NameSpace(10); 'Items: '+$s.Items().Count"),
    ("power-plan", "The power plan in use", "powercfg /getactivescheme | Out-String"),
    ("battery-health", "Battery wear: design capacity vs now", "$d=(Get-CimInstance -Namespace root\\wmi -ClassName BatteryStaticData -EA SilentlyContinue).DesignedCapacity; $f=(Get-CimInstance -Namespace root\\wmi -ClassName BatteryFullChargedCapacity -EA SilentlyContinue).FullChargedCapacity; if($d -and $f){'Holds '+[int](100*$f/$d)+'% of what it did new ('+$f+' of '+$d+' mWh)'}else{'Not reported.'}"),
    ("sleep-blockers", "What's keeping the laptop awake", "powercfg /requests | Out-String"),
    ("last-boot", "When the laptop last started, and why it last shut down", "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime; Get-WinEvent -FilterHashtable @{LogName='System';Id=1074} -MaxEvents 3 -EA SilentlyContinue | ft TimeCreated,Message -Wrap | Out-String"),
    ("crashes", "Recent app crashes", "Get-WinEvent -FilterHashtable @{LogName='Application';Id=1000} -MaxEvents 15 -EA SilentlyContinue | %{ $_.TimeCreated.ToString('g')+'  '+$_.Properties[0].Value }"),
    ("bluescreens", "Blue screens (system crashes)", "Get-WinEvent -FilterHashtable @{LogName='System';Id=1001;ProviderName='Microsoft-Windows-WER-SystemErrorReporting'} -MaxEvents 10 -EA SilentlyContinue | ft TimeCreated,Message -Wrap | Out-String; 'Empty means none.'"),
    ("env", "Environment variables (no values that look like secrets)", "Get-ChildItem env: | ? Name -notmatch 'KEY|TOKEN|SECRET|PASS' | ft Name,Value -Auto -Wrap | Out-String"),
    ("path", "Folders Windows searches for programs (PATH)", "$env:Path -split ';' | ? {$_}"),
    ("python", "Python versions installed", "py -0p 2>&1 | Out-String; Get-Command python -All -EA SilentlyContinue | ft Source -Auto | Out-String"),
    ("node", "Node.js version", "node --version 2>&1"),
    ("git", "Git version", "git --version 2>&1"),
    ("winget-upgrades", "Apps with updates available (from winget)", "winget upgrade --accept-source-agreements 2>&1 | Out-String"),
    ("timezone", "Time zone and clock sync", "Get-TimeZone | fl Id,DisplayName | Out-String; w32tm /query /status 2>&1 | Out-String"),
    ("display", "Screens and their resolution", "Get-CimInstance Win32_VideoController | ft Name,CurrentHorizontalResolution,CurrentVerticalResolution,CurrentRefreshRate -Auto | Out-String"),
    ("audio", "Sound devices", "Get-CimInstance Win32_SoundDevice | ft Name,Status -Auto | Out-String"),
    ("printers", "Printers", "Get-Printer | ft Name,DriverName,PortName -Auto | Out-String"),
    ("fonts-count", "How many fonts are installed", "(Get-ChildItem $env:windir\\Fonts).Count"),
    ("windows-features", "Optional Windows features turned on", "Get-WindowsOptionalFeature -Online -EA SilentlyContinue | ? State -eq Enabled | select -First 60 FeatureName | ft -Auto | Out-String"),
    ("wsl", "Windows Subsystem for Linux distros", "wsl -l -v 2>&1 | Out-String"),
    ("hyperv", "Is Hyper-V / virtualization on?", "Get-CimInstance Win32_ComputerSystem | fl HypervisorPresent | Out-String"),
    ("gpu-drivers", "Graphics driver version and date", "Get-CimInstance Win32_VideoController | ft Name,DriverVersion,DriverDate -Auto | Out-String"),
    ("cpu-top", "The programs using the processor most right now", "Get-Process | sort CPU -Desc | select -First 12 Name,Id,@{n='CPU s';e={[int]$_.CPU}},@{n='MB';e={[int]($_.WS/1MB)}} | ft -Auto | Out-String"),
    ("handles", "Programs holding the most handles (leaks show up here)", "Get-Process | sort Handles -Desc | select -First 12 Name,Id,Handles | ft -Auto | Out-String"),
    ("pagefile", "The page file (extra memory on disk)", "Get-CimInstance Win32_PageFileUsage | ft Name,AllocatedBaseSize,CurrentUsage,PeakUsage -Auto | Out-String"),
])


# -- pentest: your own laptop and home network ------------------------------------------------------
COMMON_PORTS = [21, 22, 23, 25, 53, 80, 81, 88, 110, 111, 135, 139, 143, 389, 443, 445, 465, 515, 548, 554, 587, 631, 993, 995, 1080,
                1433, 1521, 1723, 1883, 1900, 2049, 2179, 3000, 3306, 3389, 4444, 5000, 5001, 5060, 5353, 5357, 5432, 5555, 5800, 5900,
                5985, 5986, 6379, 7000, 7070, 8000, 8008, 8009, 8080, 8081, 8088, 8443, 8765, 8888, 9000, 9090, 9100, 9200, 10000, 11434,
                27017, 32400, 49152, 62078]
PORT_NAMES = {21: "FTP", 22: "SSH", 23: "Telnet (unsafe)", 25: "mail", 53: "DNS", 80: "web", 135: "Windows RPC", 139: "NetBIOS", 443: "web (secure)",
              445: "Windows file sharing", 515: "printer", 548: "Apple file sharing", 554: "camera stream", 631: "printer", 1883: "MQTT (smart home)",
              1900: "UPnP", 3306: "MySQL", 3389: "Remote Desktop", 4444: "often used by attack tools", 5000: "dev server / UPnP", 5353: "mDNS",
              5357: "Windows device discovery", 5432: "PostgreSQL", 5555: "Android debugging (risky if open)", 5900: "VNC screen sharing",
              5985: "WinRM", 6379: "Redis", 8000: "Shared Canvas / dev server", 8008: "Chromecast", 8009: "Chromecast", 8080: "web (alt)",
              8443: "web (alt secure)", 8765: "Shared Canvas phone link", 9100: "printer", 11434: "Ollama", 27017: "MongoDB", 32400: "Plex", 62078: "iPhone sync"}


def _private(host: str) -> str:
    """Only this laptop or a device on your own private network. Returns the address."""
    if not HOST.match(host or ""):
        raise ValueError("Give an address on your own network, like 192.168.1.1, or localhost.")
    try:
        address = socket.gethostbyname(host)
    except OSError:
        raise ValueError(f"Couldn't find {host}.") from None
    ip = ipaddress.ip_address(address)
    if not (ip.is_private or ip.is_loopback) or ip.is_multicast or ip.is_unspecified:
        raise ValueError("Scans only go to this laptop or devices on your own home network (addresses like 192.168.x.x or 10.x.x.x). "
                         "Scanning someone else's computer without permission is illegal.")
    return address


def _public(host: str) -> str:
    host = (host or "").strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if not HOST.match(host) or "." not in host:
        raise ValueError("Give a site's name, like example.com.")
    from .web import WebError, check_public
    try:
        check_public(f"https://{host}/")
    except WebError as e:
        raise ValueError(str(e)) from None
    return host


def _knock(address: str, port: int, wait: float = 0.6) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(wait)
        return s.connect_ex((address, port)) == 0


def portscan(arg: str) -> str:
    address = _private(arg or "127.0.0.1")
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(32) as pool:
        found = [p for p, up in zip(COMMON_PORTS, pool.map(lambda p: _knock(address, p), COMMON_PORTS)) if up]
    lines = [f"{address}: {len(found)} of {len(COMMON_PORTS)} common ports open ({time.perf_counter() - started:.1f} s)"]
    lines += [f"  {p:>5}  {PORT_NAMES.get(p, '')}" for p in found]
    risky = [p for p in found if p in (23, 4444, 5555, 5900, 3389, 6379, 27017, 21)]
    if risky:
        lines.append("Worth closing if you don't use them: " + ", ".join(f"{p} ({PORT_NAMES.get(p, '')})" for p in risky))
    return "\n".join(lines)


def portscan_range(arg: str) -> str:
    parts = (arg or "").split()
    if len(parts) != 3:
        raise ValueError("portscan-range <address> <from> <to>, like portscan-range 192.168.1.1 1 1024 (at most 2000 ports).")
    address, low, high = _private(parts[0]), int(parts[1]), int(parts[2])
    if not (1 <= low <= high <= 65535) or high - low > 2000:
        raise ValueError("Ports 1 to 65535, at most 2000 at a time.")
    started = time.perf_counter()
    ports = range(low, high + 1)
    with concurrent.futures.ThreadPoolExecutor(64) as pool:
        found = [p for p, up in zip(ports, pool.map(lambda p: _knock(address, p, 0.4), ports)) if up]
    return f"{address} ports {low}-{high}: open {', '.join(map(str, found)) or 'none'} ({time.perf_counter() - started:.1f} s)"


def lan_devices(arg: str = "") -> str:
    """The devices on your home network: knocks gently on each address of this network (a /24) and lists who answers."""
    mine = _my_lan()
    if not mine:
        return "This laptop isn't on a home network right now."
    net = ipaddress.ip_network(f"{mine}/24", strict=False)
    hosts = [str(h) for h in net.hosts()]

    def alive(h: str) -> bool:
        return any(_knock(h, p, 0.25) for p in (80, 443, 445, 22, 8008, 62078, 5353, 139))
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(64) as pool:
        up = [h for h, ok in zip(hosts, pool.map(alive, hosts)) if ok]
    arp = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout
    seen = set(re.findall(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-f-]{17})\s+dynamic", arp, re.I))
    rows = {h: "" for h in up} | {ip: mac for ip, mac in seen if ipaddress.ip_address(ip) in net}
    lines = [f"Your network {net} ({time.perf_counter() - started:.1f} s). This laptop is {mine}."]
    for ip in sorted(rows, key=lambda x: ipaddress.ip_address(x)):
        try:
            name = socket.gethostbyaddr(ip)[0]
        except OSError:
            name = ""
        lines.append(f"  {ip:<15} {rows[ip]:<18} {name}")
    lines.append("A device you don't recognize? Check your router's device list, and change the Wi-Fi password if needed.")
    return "\n".join(lines)


def _my_lan() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent: it only picks the adapter that leads out
            address = s.getsockname()[0]
    except OSError:
        return ""
    return address if ipaddress.ip_address(address).is_private else ""


def banner(arg: str) -> str:
    parts = (arg or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        raise ValueError("banner <address> <port>, like banner 192.168.1.1 22")
    address, port = _private(parts[0]), int(parts[1])
    with socket.create_connection((address, port), timeout=3) as s:
        s.settimeout(3)
        if port in (80, 8080, 8000, 8008, 8081, 8888):
            s.sendall(f"HEAD / HTTP/1.0\r\nHost: {address}\r\n\r\n".encode())
        try:
            data = s.recv(1024)
        except socket.timeout:
            data = b""
    text = data.decode("utf-8", "replace").strip()
    return text[:1500] or "It's open but said nothing first."


def router_check(arg: str = "") -> str:
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | sort RouteMetric | select -First 1).NextHop"],
                         capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout.strip()
    if not out:
        return "No router found."
    lines = [f"Router {out}", portscan(out)]
    for p in (80, 443, 8080):
        if _knock(out, p):
            try:
                lines.append(f"Its web page on {p}: " + banner(f"{out} {p}").splitlines()[0][:120])
            except Exception:
                pass
    lines.append("Tips: change the router's admin password from the default, turn off WPS and UPnP if you don't need them, use WPA2/WPA3, and update its firmware.")
    return "\n".join(lines)


def tls(arg: str) -> str:
    host = _public(arg)
    try:  # the trusted authorities Python ships with; Windows' own store can be missing some in this Python
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    started = time.perf_counter()
    with socket.create_connection((host, 443), timeout=8) as raw, context.wrap_socket(raw, server_hostname=host) as s:
        cert, version, cipher = s.getpeercert(), s.version(), s.cipher()
    ends = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    issuer = dict(x[0] for x in cert.get("issuer", ()))
    names = [v for k, v in cert.get("subjectAltName", ()) if k == "DNS"]
    days = (ends - datetime.now(timezone.utc)).days
    return "\n".join([f"{host}: {version}, {cipher[0]} ({time.perf_counter() - started:.2f} s)", f"Issued by {issuer.get('organizationName', issuer.get('commonName', '?'))}",
                      f"Valid until {ends:%d %b %Y} ({days} days{' — expiring soon' if days < 21 else ''})", f"Covers {', '.join(names[:8])}{' …' if len(names) > 8 else ''}",
                      "The certificate checks out (signed by a trusted authority and matches the name)."])


async def _fetch(host: str, path: str = "/", method: str = "GET"):
    import httpx

    from .web import USER_AGENT, _get
    async with httpx.AsyncClient(timeout=12, headers={"User-Agent": USER_AGENT}, follow_redirects=False) as client:
        if method == "GET":
            return await _get(client, f"https://{host}{path}")
        return await client.request(method, f"https://{host}{path}")


def _run(coro):
    import asyncio
    return asyncio.run(coro)


SECURITY_HEADERS = {"strict-transport-security": "forces HTTPS", "content-security-policy": "limits what scripts can run",
                    "x-frame-options": "stops the page being framed (clickjacking)", "x-content-type-options": "stops type guessing",
                    "referrer-policy": "limits what's shared when you click away", "permissions-policy": "limits camera, mic, location"}


def headers(arg: str) -> str:
    host = _public(arg)
    r = _run(_fetch(host))
    lines = [f"https://{host}/ answered {r.status_code}"]
    for name, why in SECURITY_HEADERS.items():
        lines.append(f"  {'✓' if name in r.headers else '✗'} {name}: {r.headers.get(name, 'missing')[:90]}  ({why})")
    for name in ("server", "x-powered-by"):
        if name in r.headers:
            lines.append(f"  ! {name}: {r.headers[name]} (tells attackers the software and version)")
    for cookie in r.headers.get_list("set-cookie"):
        flags = cookie.lower()
        lines.append(f"  cookie {cookie.split('=')[0]}: {'Secure ' if 'secure' in flags else 'NOT Secure '}{'HttpOnly ' if 'httponly' in flags else 'not HttpOnly '}{'SameSite' if 'samesite' in flags else 'no SameSite'}")
    return "\n".join(lines)


def robots(arg: str) -> str:
    host = _public(arg)
    r = _run(_fetch(host, "/robots.txt"))
    return r.text[:4000] if r.status_code == 200 else f"No robots.txt ({r.status_code})."


def security_txt(arg: str) -> str:
    host = _public(arg)
    r = _run(_fetch(host, "/.well-known/security.txt"))
    return r.text[:3000] if r.status_code == 200 else f"No security.txt ({r.status_code}): the site doesn't say where to report security problems."


def redirects(arg: str) -> str:
    host = _public(arg)
    import httpx
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        r = client.get(f"http://{host}/")
    where = r.headers.get("location", "")
    return f"http://{host}/ → {r.status_code} {where or '(no redirect)'}\n" + ("Good: plain HTTP sends you to HTTPS." if where.startswith("https://") else "It doesn't send plain HTTP visitors to HTTPS.")


def email_security(arg: str) -> str:
    host = _public(arg)
    out = []
    for kind, name in (("TXT", host), ("TXT", f"_dmarc.{host}")):
        found = subprocess.run(["powershell", "-NoProfile", "-Command", f"Resolve-DnsName {name} -Type {kind} -EA SilentlyContinue | % {{ $_.Strings -join '' }}"],
                               capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout
        out += [line for line in found.splitlines() if line.lower().startswith(("v=spf1", "v=dmarc1"))]
    spf = next((x for x in out if x.lower().startswith("v=spf1")), "")
    dmarc = next((x for x in out if x.lower().startswith("v=dmarc1")), "")
    return "\n".join([f"SPF: {spf or 'missing (anyone can pretend to send mail as this domain)'}", f"DMARC: {dmarc or 'missing'}"])


PY: dict[str, tuple[str, str, object]] = {
    "portscan": ("pentest", "portscan [address]: which common ports are open on this laptop (default) or a device on your home network", portscan),
    "portscan-range": ("pentest", "portscan-range <address> <from> <to>: every port in a range, on your own network", portscan_range),
    "lan-devices": ("pentest", "Every device on your home network that answers (spot one you don't know)", lan_devices),
    "banner": ("pentest", "banner <address> <port>: what a service on your network says about itself", banner),
    "router-check": ("pentest", "Your router's open ports and admin page, with tips", router_check),
    "tls": ("pentest", "tls <site>: a site's HTTPS certificate and encryption", tls),
    "headers": ("pentest", "headers <site>: which security headers a site sends, and its cookie flags", headers),
    "robots": ("pentest", "robots <site>: what a site asks search engines not to look at", robots),
    "security-txt": ("pentest", "security-txt <site>: where a site wants security problems reported", security_txt),
    "redirects": ("pentest", "redirects <site>: does plain http:// send you to https://?", redirects),
    "email-security": ("pentest", "email-security <domain>: SPF and DMARC (protection against fake emails from it)", email_security),
}
add("pentest", [
    ("self-scan", "This laptop's open ports, as another device on your Wi-Fi would see them", "$ip=(Get-NetIPAddress -AddressFamily IPv4 | ? {$_.PrefixOrigin -in 'Dhcp','Manual' -and $_.IPAddress -notmatch '^169'} | select -First 1).IPAddress; 'This laptop on the network: '+$ip; Get-NetTCPConnection -State Listen | ? {$_.LocalAddress -in '0.0.0.0','::',$ip} | %{ $p=Get-Process -Id $_.OwningProcess -EA SilentlyContinue; [pscustomobject]@{Port=$_.LocalPort;Program=$p.Name} } | sort Port -Unique | ft -Auto | Out-String"),
    ("exposed-services", "Which open ports the firewall actually lets in from other devices", "Get-NetTCPConnection -State Listen | ? LocalAddress -notmatch '^(127\\.|::1)' | select -Unique LocalPort,OwningProcess | %{ $port=$_.LocalPort; $p=(Get-Process -Id $_.OwningProcess -EA SilentlyContinue).Name; $r=Get-NetFirewallPortFilter -Protocol TCP -EA SilentlyContinue | ? {$_.LocalPort -eq $port} | Get-NetFirewallRule -EA SilentlyContinue | ? {$_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow'}; \"$port $p : \"+$(if($r){'allowed in by '+(($r|select -First 2).DisplayName -join ', ')}else{'no port rule (may still be allowed per program)'}) }"),
    ("privesc-check", "Common ways a program could get admin rights here (a quick look, not a full audit)", "'Unquoted service paths:'; Get-CimInstance Win32_Service | ? {$_.PathName -and $_.PathName -notmatch '^\"' -and $_.PathName -match '^[^\"]+\\s[^\"]*\\.exe'} | %{'  '+$_.Name}; 'AlwaysInstallElevated (MSI as admin): '+(Get-ItemProperty HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\Installer -EA SilentlyContinue).AlwaysInstallElevated; 'Stored Windows credentials:'; cmdkey /list | Out-String; 'You are admin: '+([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"),
    ("stored-creds", "Saved Windows credentials (names only, never the passwords)", "cmdkey /list | Out-String"),
    ("whoami", "Who you are, your groups and privileges", "whoami /all | Out-String"),
    ("token-privs", "Special privileges your account has", "whoami /priv | Out-String"),
    ("upnp", "Is UPnP on (lets apps open router ports by themselves)?", "Get-Service SSDPSRV,upnphost -EA SilentlyContinue | ft Name,Status,StartType -Auto | Out-String"),
    ("mdns-names", "Names devices announce on your network", "Get-DnsClientCache | ? Entry -match '\\.local$' | ft Entry,Data -Auto | Out-String; 'Empty means none seen recently.'"),
    ("smb-sessions", "Who's connected to this laptop's shares right now", "Get-SmbSession -EA SilentlyContinue | ft ClientComputerName,ClientUserName,NumOpens -Auto | Out-String; 'Empty means nobody.'"),
    ("smb-outbound", "Shares on other devices this laptop is connected to", "Get-SmbConnection -EA SilentlyContinue | ft ServerName,ShareName,UserName,Dialect -Auto | Out-String"),
    ("rdp-history", "Computers this laptop has Remote-Desktopped to", "Get-ChildItem 'HKCU:\\Software\\Microsoft\\Terminal Server Client\\Servers' -EA SilentlyContinue | %{ $_.PSChildName }; 'Empty means none.'"),
    ("wifi-password-strength", "Is your current Wi-Fi password long enough? (shows only its length)", "$s=((netsh wlan show interfaces) -match '^\\s*SSID') -replace '.*:\\s*',''; if($s){ $k=((netsh wlan show profile name=\"$($s[0].Trim())\" key=clear) -match 'Key Content') -replace '.*:\\s*',''; if($k){'Length: '+$k.Trim().Length+$(if($k.Trim().Length -lt 12){' — make it 12 or more'}else{' — good'})}else{'Needs admin to read.'} }else{'Not on Wi-Fi.'}"),
    ("ports-unusual", "Listening ports above 1024 that aren't from well-known apps", "Get-NetTCPConnection -State Listen | ? {$_.LocalPort -gt 1024 -and $_.LocalPort -lt 49152} | %{ $p=Get-Process -Id $_.OwningProcess -EA SilentlyContinue; [pscustomobject]@{Port=$_.LocalPort;Program=$p.Name;Path=$p.Path} } | sort Port -Unique | ft -Auto -Wrap | Out-String"),
    ("named-pipes", "Named pipes open (programs talking to each other locally)", "[System.IO.Directory]::GetFiles('\\\\.\\pipe\\') | select -First 80 | %{ $_ -replace '.*\\\\','' }"),
    ("dll-hijack-dirs", "Program folders that ordinary users can write to", "Get-ChildItem $env:ProgramFiles,${env:ProgramFiles(x86)} -Directory -EA SilentlyContinue | %{ $a=(Get-Acl $_.FullName).Access | ? {$_.IdentityReference -match 'Users|Everyone|Authenticated' -and $_.FileSystemRights -match 'Write|Modify|FullControl' -and $_.AccessControlType -eq 'Allow'}; if($a){$_.FullName} }; 'Empty is good.'"),
    ("autoruns-summary", "Everything set to start automatically, in one list", "Get-CimInstance Win32_StartupCommand | %{ 'startup  '+$_.Name+'  '+$_.Command }; Get-ScheduledTask | ? {$_.TaskPath -notmatch '^\\\\Microsoft\\\\' -and $_.State -ne 'Disabled'} | %{ 'task     '+$_.TaskName }; Get-CimInstance Win32_Service -Filter \"StartMode='Auto'\" | ? {$_.PathName -notmatch '\\\\Windows\\\\'} | %{ 'service  '+$_.Name }"),
])

for _name, (_group, _about, _fn) in PY.items():
    C[_name] = (_group, _about, ("py", _fn))

TAKES_WORD = {"traceroute", "dns", "dns-mx", "dns-txt", "dns-ns", "reverse-dns", "port-check"} | set(PY)
WORD_REQUIRED = TAKES_WORD - {"portscan", "lan-devices", "router-check"}


def _ps_word(name: str, arg: str) -> str:
    """The one word a PowerShell command takes: a host name, address, or "name port". Checked so nothing else fits."""
    parts = arg.split()
    if name == "port-check":
        if len(parts) != 2 or not HOST.match(parts[0]) or not parts[1].isdigit() or not 0 < int(parts[1]) < 65536:
            raise ValueError("port-check <name> <port>, like port-check google.com 443")
        return f"{parts[0]} {int(parts[1])}"
    if len(parts) != 1 or not HOST.match(parts[0]):
        raise ValueError(f"{name} needs a name or address, like {name} example.com")
    return parts[0]


def _plain_error(stderr: str) -> str:
    """PowerShell sometimes writes its errors as XML (CLIXML): just the words."""
    stderr = stderr.strip()
    if stderr.startswith("#< CLIXML"):
        parts = re.findall(r'<S S="Error">(.*?)</S>', stderr, re.S)
        stderr = "".join(parts).replace("_x000D_", "").replace("_x000A_", "\n")
        stderr = re.sub(r"&lt;|&gt;|&amp;|&quot;", lambda m: {"&lt;": "<", "&gt;": ">", "&amp;": "&", "&quot;": '"'}[m.group()], stderr).strip()
    return stderr


def run(name: str, arg: str = "") -> str:
    """Run one library command. Raises KeyError if it isn't one, ValueError for a bad word."""
    group, about, (kind, body) = C[name]
    arg = (arg or "").strip()
    if name in WORD_REQUIRED and not arg:
        raise ValueError(about)
    if kind == "py":
        return str(body(arg))[:MAX_OUT]
    word = _ps_word(name, arg) if name in TAKES_WORD else ""
    script = (f"$arg = '{word}'\n" if word else "") + "$ProgressPreference='SilentlyContinue'\n" + body
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
                              capture_output=True, text=True, timeout=90, creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return f"{name} took over 90 seconds, so it was stopped."
    text = "\n".join(line.rstrip() for line in (done.stdout or "").splitlines()).strip()
    problem = _plain_error(done.stderr or "")
    if not text and problem:
        admin = re.search(r"denied|admin|privilege|elevat|unauthorized", problem, re.I)
        text = ("This one needs the app to run as administrator, so Windows wouldn't show it." if admin else "It couldn't read that.") + \
            "\n" + (problem.splitlines() or [""])[0][:300]
    return (text or "(nothing to show)")[:MAX_OUT]


def help_text() -> str:
    width = max(map(len, C)) + 2
    lines = []
    for group, title in GROUPS.items():
        rows = [(n, a) for n, (g, a, _) in C.items() if g == group]
        if rows:
            lines += ["", f"{title} ({len(rows)}):", *[f"  {n.ljust(width)}{a}" for n, a in rows]]
    return "\n".join(lines).strip()
