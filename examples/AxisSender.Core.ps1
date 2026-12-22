#Requires -Version 5.1
# Shared sender logic. Loading this file sends no requests and changes no settings.

function Get-AxisSenderPairing([string]$Path) {
    if (!(Test-Path -LiteralPath $Path)) { return $null }
    $file=Get-Item -LiteralPath $Path -ErrorAction Stop
    if($file.PSIsContainer -or $file.Length -gt 16384) { throw 'The paired Tester configuration is invalid. Download Tester again from PlateLog Admin.' }
    try {
        $config=[IO.File]::ReadAllText($file.FullName,[Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop
        $target=Get-AxisSenderUri ([string]$config.uri)
        if($config.version -ne 1 -or $config.camera_id -cne 'platelog-tester' -or
           $config.username -cne 'platelog-tester' -or $config.password -cnotmatch '^[A-Za-z0-9_-]{43}$' -or
           $target.Scheme -ne 'https' -or $target.AbsolutePath -cne '/api/axis/platelog-tester/events') { throw 'Invalid pairing' }
        $samples=@{}
        foreach($kind in @('registered','offboarded','unregistered')){
            $samples[$kind]=[pscustomobject]@{Plates=@();Total=0}
            $property=$kind+'_sample'
            if(!$config.PSObject.Properties[$property]){continue}
            $sample=$config.$property
            if($sample.plates-isnot[Array]-or$sample.total-isnot[int]-or$sample.total-lt0){throw 'Invalid registration sample'}
            $plates=@($sample.plates);$total=$sample.total
            if($plates.Count-gt100-or$plates.Count-gt$total){throw 'Invalid registration sample'}
            foreach($plate in $plates){if($plate-isnot[string]-or$plate-cnotmatch'^[A-Z0-9]{1,32}$'){throw 'Invalid registration sample'}}
            if(@($plates|Select-Object -Unique).Count-ne$plates.Count){throw 'Invalid registration sample'}
            $samples[$kind]=[pscustomobject]@{Plates=$plates;Total=$total}
        }
        $all=@($samples.registered.Plates)+@($samples.offboarded.Plates)+@($samples.unregistered.Plates)
        if(@($all|Select-Object -Unique).Count-ne$all.Count){throw 'Overlapping scenario samples'}
        return [pscustomobject]@{Uri=$target.AbsoluteUri;Username=[string]$config.username;Password=[string]$config.password;
            RegisteredPlates=$samples.registered.Plates;RegisteredTotal=$samples.registered.Total;
            OffboardedPlates=$samples.offboarded.Plates;OffboardedTotal=$samples.offboarded.Total;
            UnregisteredPlates=$samples.unregistered.Plates}
    } catch { throw 'The paired Tester configuration is invalid. Download Tester again from PlateLog Admin.' }
}

function New-AxisSenderCredential([string]$Username,[string]$Password) {
    # Avoid module auto-loading: a Windows PowerShell process can inherit PS7 module paths.
    $secret=[Security.SecureString]::new()
    try {
        for($index=0;$index-lt$Password.Length;$index++) { $secret.AppendChar($Password[$index]) }
        $secret.MakeReadOnly()
        return [pscredential]::new($Username,$secret)
    } catch { $secret.Dispose();throw }
}

function Get-AxisSenderPairedCredential($Pairing,[string]$Uri) {
    if(!$Pairing -or ![string]::Equals($Pairing.Uri,(Get-AxisSenderUri $Uri).AbsoluteUri,[StringComparison]::Ordinal)) {
        throw 'The paired Tester sends only to its configured PlateLog endpoint. Download a new Tester to change servers.'
    }
    return New-AxisSenderCredential $Pairing.Username $Pairing.Password
}

function Get-AxisSenderUri([string]$Value) {
    $target = $null
    if (![uri]::TryCreate($Value.Trim(),[UriKind]::Absolute,[ref]$target) -or
        $target.Scheme -notin 'http','https' -or $target.UserInfo -or $target.Query -or $target.Fragment -or
        $target.AbsolutePath -notmatch '/api/axis/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}/events$') {
        throw 'Copy the complete camera POST URL from Admin > Axis cameras, for example https://server:8766/api/axis/entry/events. Supply credentials separately.'
    }
    return $target
}

function Read-AxisSenderJpeg([string]$Path) {
    $resolved = (Resolve-Path -LiteralPath $Path -ErrorAction Stop).ProviderPath
    if ([IO.Path]::GetExtension($resolved).ToLowerInvariant() -notin '.jpg','.jpeg') { throw 'Choose a JPEG image (.jpg or .jpeg).' }
    $file = [IO.File]::Open($resolved,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    try {
        if ($file.Length -lt 1 -or $file.Length -gt 3MB) { throw 'Choose a JPEG no larger than 3 MB.' }
        $bytes = [byte[]]::new([int]$file.Length)
        $position = 0
        while ($position -lt $bytes.Length) {
            $read = $file.Read($bytes,$position,$bytes.Length-$position)
            if (!$read) { throw 'The selected image could not be read completely.' }
            $position += $read
        }
    } finally { $file.Dispose() }
    Add-Type -AssemblyName System.Drawing
    $stream = [IO.MemoryStream]::new($bytes,$false)
    $image = $null
    try {
        $image = [Drawing.Image]::FromStream($stream,$true,$true)
        if ($image.RawFormat.Guid -ne [Drawing.Imaging.ImageFormat]::Jpeg.Guid) { throw 'The selected file is not a JPEG image.' }
        if ([long]$image.Width*$image.Height -gt 12000000) { throw 'Choose a JPEG no larger than 12 megapixels.' }
        return [pscustomobject]@{Path=$resolved;Bytes=$bytes;Width=$image.Width;Height=$image.Height}
    } catch {
        if ($_.Exception.Message -like 'Choose *' -or $_.Exception.Message -like 'The selected *') { throw }
        throw 'The selected file is not a readable JPEG image.'
    } finally { if ($image) { $image.Dispose() }; $stream.Dispose() }
}

function Get-AxisSenderJpegFiles([string]$Directory) {
    if(!(Test-Path -LiteralPath $Directory -PathType Container)) { throw 'Choose a folder containing JPG or JPEG images.' }
    $files=@(Get-ChildItem -LiteralPath $Directory -File -ErrorAction Stop | Where-Object {
        $_.Extension.ToLowerInvariant() -in '.jpg','.jpeg' -and $_.Length -gt 0 -and $_.Length -le 3MB -and
        !($_.Attributes -band [IO.FileAttributes]::ReparsePoint)
    })
    if(!$files.Count) { throw 'This folder has no JPG or JPEG files within the 3 MB limit. Subfolders are not searched.' }
    return $files
}

function Get-AxisSenderRandomJpegPath([string]$Directory,[string]$PreviousPath='') {
    $files=@(Get-AxisSenderJpegFiles $Directory)
    if($files.Count -gt 1 -and $PreviousPath) { $files=@($files | Where-Object FullName -NE $PreviousPath) }
    return $files[(Get-Random -Minimum 0 -Maximum $files.Count)].FullName
}

function New-AxisSenderPayload {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Registration,[string]$Make='',[string]$Model='',[string]$Colour='',
          [DateTimeOffset]$Timestamp=[DateTimeOffset]::Now,[string]$ImagePath='',
          [string]$CarId=('sim-'+[Guid]::NewGuid().ToString('N')),
          [string]$PacketCounter=([DateTime]::UtcNow.Ticks.ToString([Globalization.CultureInfo]::InvariantCulture)),
          [ValidateSet('new','update','lost')][string]$State='new',
          [ValidateSet('in','out','unknown')][string]$Direction='in',
          [ValidateSet('front','rear','unknown')][string]$VehicleView='front')
    $plate = [regex]::Replace($Registration.Normalize([Text.NormalizationForm]::FormKC).ToUpperInvariant(),'[\s-]+','')
    if ($plate -notmatch '^[A-Z0-9]{1,32}$') { throw 'Enter a registration of 1-32 letters or numbers. Spaces and hyphens are removed.' }
    foreach ($item in @($Make,$Model,$Colour)) {
        if ($item.Length -gt 128 -or $item -match '[\x00-\x1f\x7f]') { throw 'Make, model and colour must be 128 characters or fewer, without control characters.' }
    }
    if ($CarId.Length -gt 128 -or !$CarId -or $PacketCounter -notmatch '^\d{1,18}$') { throw 'Invalid simulated track identifier or packet counter.' }
    $milliseconds = $Timestamp.ToUnixTimeMilliseconds()
    if ($milliseconds -lt 0) { throw 'Choose a timestamp on or after 1 January 1970.' }
    $photo = $null
    if ($ImagePath) { $photo = Read-AxisSenderJpeg $ImagePath }
    $event = [ordered]@{
        packetCounter=$PacketCounter;capture_timestamp=[string]$milliseconds;frame_timestamp=[string]$milliseconds
        capture_ts=([string]$milliseconds+'000000')
        datetime=$Timestamp.ToString('yyyyMMdd HHmmssfff',[Globalization.CultureInfo]::InvariantCulture)
        plateText=$plate;plateUnicode=$plate;plateUTF8=$plate;plateASCII=$plate
        plateCountry='AUS';'plateISO3166-2'='AU-NSW';plateType='(null)';plateRegion='NSW';plateRegionCode='NSW'
        plateList='';plateListMode='';plateListDescription='';plateConfidence='0.950000'
        carState=$State.ToLowerInvariant();roiID='1';geotag=[ordered]@{lat=0.0;lon=0.0}
        imageType='plate';plateImageType='jpeg';plateImageSize=$(if($photo){[string]$photo.Bytes.Length}else{'0'})
        carMoveDirection=$Direction.ToLowerInvariant();timeProcessing='0';plateCoordinates=@(0,0,0,0);plateCoordinatesRelative=@(0,0,0,0)
        carID=$CarId;GEOtarget='Camera';imagesURI=@();ImageArray=@()
        imageFile='';imageFile2='';profileID='1'
        vehicle_info=[ordered]@{view=$VehicleView.ToLowerInvariant();type='CAR';make=$Make.Trim();model=$Model.Trim();color=$Colour.Trim()}
        camera_info=[ordered]@{SerialNumber='020000000001';ProdShortName='AXIS Q1700-LE';IPAddress='192.0.2.1';MACAddress='020000000001'}
        sensorProviderID='192.0.2.1'
    }
    if ($photo) {
        $event.ImageArray=@([ordered]@{ImageType='';ImageFormat='jpg';BinaryImage=[Convert]::ToBase64String($photo.Bytes)})
        $event.imageFile='localdata/images/simulated.jpg';$event.imageFile2=$event.imageFile
    }
    $json = $event | ConvertTo-Json -Depth 8 -Compress
    $escaped = ($plate.ToCharArray() | ForEach-Object { '\u{0:X4}' -f [int]$_ }) -join ''
    foreach ($field in 'plateText','plateUnicode') { $json=$json.Replace(('"{0}":"{1}"' -f $field,$plate),('"{0}":"{1}"' -f $field,$escaped)) }
    $body = [Text.UTF8Encoding]::new($false).GetBytes($json)
    if ($body.Length -gt 13MB) { throw 'The event exceeds PlateLog''s 13 MB request limit.' }
    return [pscustomobject]@{Event=$event;Json=$json;Body=$body;Registration=$plate;Timestamp=$Timestamp;Image=$photo}
}

function New-AxisSenderPassage {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Registration,[string]$Make='',[string]$Model='',[string]$Colour='',
          [DateTimeOffset]$Timestamp=[DateTimeOffset]::Now,[string]$ImagePath='',
          [ValidateSet('in','out')][string]$Direction='in',
          [ValidateSet('front','rear')][string]$VehicleView='front',
          [string]$CarId=('sim-'+[Guid]::NewGuid().ToString('N')),
          [string]$PacketCounter=([DateTime]::UtcNow.Ticks.ToString([Globalization.CultureInfo]::InvariantCulture)))
    if($PacketCounter -notmatch '^\d{1,18}$' -or [long]$PacketCounter -ge 999999999999999999) {
        throw 'Choose a packet counter that leaves room for the Update packet.'
    }
    $common=@{Registration=$Registration;Make=$Make;Model=$Model;Colour=$Colour;CarId=$CarId;VehicleView=$VehicleView}
    $first=New-AxisSenderPayload @common -Timestamp $Timestamp -PacketCounter $PacketCounter -ImagePath $ImagePath -State 'new' -Direction 'unknown'
    $nextCounter=([long]$PacketCounter+1).ToString([Globalization.CultureInfo]::InvariantCulture)
    $update=New-AxisSenderPayload @common -Timestamp ($Timestamp.AddMilliseconds(100)) -PacketCounter $nextCounter -State 'update' -Direction $Direction
    return [pscustomobject]@{Packets=@($first,$update);Registration=$first.Registration;Timestamp=$Timestamp;Image=$first.Image;
        Direction=$Direction.ToLowerInvariant();VehicleView=$VehicleView.ToLowerInvariant()}
}

function Get-AxisSenderObservationChoice([long]$Index) {
    if($Index-lt0){throw 'Choose a non-negative observation index.'}
    $choices=@(@('in','front'),@('out','rear'),@('in','rear'),@('out','front'))
    $choice=$choices[$Index%$choices.Count]
    return [pscustomobject]@{Direction=$choice[0];VehicleView=$choice[1]}
}

function Get-AxisSenderPreview($Document,[switch]$FullImage) {
    $copy = $Document.Json | ConvertFrom-Json
    if (!$FullImage -and $copy.ImageArray.Count) { $copy.ImageArray[0].BinaryImage='[JPEG base64 hidden in this preview. Copy JSON / Save JSON includes the complete image.]' }
    return ($copy | ConvertTo-Json -Depth 8)
}

function Get-AxisSenderRandomVehicle {
    $fleet = @(
        @('Subaru','WRX Sportswagon'),@('Toyota','Corolla'),@('Toyota','Hilux'),@('Ford','Ranger'),
        @('Mazda','CX-5'),@('Honda','Civic'),@('Hyundai','i30'),@('Kia','Sportage'),@('Tesla','Model 3'),@('Volkswagen','Golf')
    )
    $vehicle = $fleet[(Get-Random -Minimum 0 -Maximum $fleet.Count)]
    $letters = -join (1..3 | ForEach-Object { [char](Get-Random -Minimum 65 -Maximum 91) })
    $colours = @('Black','White','Silver','Grey','Blue','Red','Green')
    return [pscustomobject]@{Registration=($letters+(Get-Random -Minimum 0 -Maximum 1000).ToString('D3'));
        Make=$vehicle[0];Model=$vehicle[1];Colour=$colours[(Get-Random -Minimum 0 -Maximum $colours.Count)];Timestamp=[DateTimeOffset]::Now;
        Direction=@('in','out')[(Get-Random -Minimum 0 -Maximum 2)];VehicleView=@('front','rear')[(Get-Random -Minimum 0 -Maximum 2)]}
}

function Start-AxisSenderPost {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Uri,[Parameter(Mandatory)]$Document,[pscredential]$Credential)
    $target = Get-AxisSenderUri $Uri
    if ($Credential -and $target.Scheme -ne 'https') { throw 'Use HTTPS when sending camera credentials.' }
    if ($Credential -and $Credential.UserName.Contains(':')) { throw 'HTTP Basic usernames cannot contain a colon.' }
    Add-Type -AssemblyName System.Net.Http
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect=$false;$handler.UseDefaultCredentials=$false;$handler.UseCookies=$false
    $client = [Net.Http.HttpClient]::new($handler,$true)
    $client.Timeout=[TimeSpan]::FromSeconds(20);$client.MaxResponseContentBufferSize=65536
    $request = [Net.Http.HttpRequestMessage]::new([Net.Http.HttpMethod]::Post,$target)
    $cancel = [Threading.CancellationTokenSource]::new()
    try {
        $request.Headers.ExpectContinue=$false
        $request.Content=[Net.Http.ByteArrayContent]::new([byte[]]$Document.Body)
        $request.Content.Headers.ContentType=[Net.Http.Headers.MediaTypeHeaderValue]::new('application/json')
        $request.Content.Headers.ContentType.CharSet='utf-8'
        if ($Credential) {
            $pair = $Credential.UserName+':'+$Credential.GetNetworkCredential().Password
            $bytes = [Text.Encoding]::UTF8.GetBytes($pair)
            try { $encoded=[Convert]::ToBase64String($bytes) } finally { [Array]::Clear($bytes,0,$bytes.Length);$pair=$null }
            $request.Headers.Authorization=[Net.Http.Headers.AuthenticationHeaderValue]::new('Basic',$encoded)
            $encoded=$null
        }
        $task=$client.SendAsync($request,[Net.Http.HttpCompletionOption]::ResponseContentRead,$cancel.Token)
        return [pscustomobject]@{Task=$task;Client=$client;Request=$request;Cancellation=$cancel;Document=$Document;Disposed=$false}
    } catch { $request.Dispose();$client.Dispose();$cancel.Dispose();throw }
}

function Get-AxisSenderPostResult($Operation) {
    if (!$Operation.Task.IsCompleted) { throw 'The request is still running.' }
    $response = $Operation.Task.GetAwaiter().GetResult()
    try {
        $raw=$response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        $parsed=$null
        try { $parsed=$raw | ConvertFrom-Json -ErrorAction Stop } catch { }
        $recognised=$parsed -and $parsed.PSObject.Properties['passage_id'] -and $parsed.PSObject.Properties['packet_id'] -and $parsed.PSObject.Properties['duplicate']
        return [pscustomobject]@{Status=[int]$response.StatusCode;Accepted=([int]$response.StatusCode -eq 200 -and [bool]$recognised);
            Response=$raw;Parsed=$parsed;Registration=$Operation.Document.Registration}
    } finally { $response.Dispose() }
}

function Test-AxisSenderCertificateRejection([Exception]$Exception) {
    while ($Exception) {
        if ($Exception -is [Net.WebException] -and $Exception.Status -eq [Net.WebExceptionStatus]::TrustFailure) {
            return $true
        }
        $Exception = $Exception.InnerException
    }
    return $false
}

function Close-AxisSenderPost($Operation) {
    if ($Operation -and !$Operation.Disposed) {
        if (!$Operation.Task.IsCompleted) { $Operation.Cancellation.Cancel() }
        $Operation.Request.Dispose();$Operation.Client.Dispose();$Operation.Cancellation.Dispose();$Operation.Disposed=$true
    }
}
