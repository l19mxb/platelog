#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$Uri='',
    [string]$ConnectionFile='',
    [switch]$NoShow,
    [string]$RenderPath,
    [ValidateRange(1, 3600)][int]$AutoSendSeconds=5
)
$ErrorActionPreference='Stop'
if(!$ConnectionFile){$ConnectionFile=Join-Path $PSScriptRoot 'PlateLog-Tester.json'}
if ($env:OS -ne 'Windows_NT') { throw 'The sender GUI requires Windows.' }
if ([Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') { throw 'Start with Windows PowerShell: powershell.exe -NoProfile -STA -ExecutionPolicy RemoteSigned -File "Start-AxisSender.ps1"' }
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
. (Join-Path $PSScriptRoot 'AxisSender.Core.ps1')
[Windows.Forms.Application]::EnableVisualStyles()

function New-AxisSenderLabel([string]$Text) {
    $label=[Windows.Forms.Label]::new();$label.Text=$Text;$label.AutoSize=$true;$label.Anchor='Left';$label.Margin=[Windows.Forms.Padding]::new(0,7,8,4)
    return $label
}
function New-AxisSenderText([string]$Text='') {
    $box=[Windows.Forms.TextBox]::new();$box.Text=$Text;$box.Dock='Fill';$box.Margin=[Windows.Forms.Padding]::new(0,4,0,4)
    return $box
}
function Add-AxisSenderRow($Table,[string]$Label,$Control,[int]$Row) {
    $Table.Controls.Add((New-AxisSenderLabel $Label),0,$Row);$Table.Controls.Add($Control,1,$Row)
}
function Set-AxisSenderStatus([string]$Text,[switch]$ErrorStatus) {
    $script:AxisSenderUi.Status.Text=$Text
    $script:AxisSenderUi.Status.ForeColor=$(if($ErrorStatus){[Drawing.Color]::Firebrick}else{[Drawing.Color]::FromArgb(29,68,89)})
}
function Reset-AxisSenderDocument([string]$Reason='Details changed. Preview or Send to build the updated payload.') {
    $u=$script:AxisSenderUi
    $u.Document=$null;$u.Passage=$null
    $u.Preview.Clear()
    $u.PreviewNote.Text=$Reason
}
function Update-AxisSenderPreview {
    $ui=$script:AxisSenderUi
    if (!$ui.Document) { return }
    $ui.Preview.Text=Get-AxisSenderPreview $ui.Document -FullImage:$ui.FullImage.Checked
    $imageText=$(if($ui.Document.Image){'{0:N0} image bytes' -f $ui.Document.Image.Bytes.Length}else{'no image'})
    $ui.PreviewNote.Text=('{0} packet | {1:N0} UTF-8 bytes | {2}. Send uses New + Update for one passage. Copy / Save uses this packet.' -f $ui.Document.Event.carState,$ui.Document.Body.Length,$imageText)
}
function Set-AxisSenderImage([string]$Path) {
    $photo=Read-AxisSenderJpeg $Path
    $stream=[IO.MemoryStream]::new($photo.Bytes,$false);$loaded=$null
    try { $loaded=[Drawing.Image]::FromStream($stream);$copy=[Drawing.Bitmap]::new($loaded) }
    finally { if($loaded){$loaded.Dispose()};$stream.Dispose() }
    $u=$script:AxisSenderUi
    if($u.Picture.Image){$u.Picture.Image.Dispose()}
    $u.Picture.Image=$copy;$u.ImagePath=$photo.Path;$u.ImageName.Text=[IO.Path]::GetFileName($photo.Path)
    $u.Tips.SetToolTip($u.ImageName,$photo.Path);Reset-AxisSenderDocument
}
function Clear-AxisSenderImage {
    $u=$script:AxisSenderUi
    if($u.Picture.Image){$u.Picture.Image.Dispose();$u.Picture.Image=$null}
    $u.ImagePath='';$u.ImageName.Text='No image selected';Reset-AxisSenderDocument
}
function New-AxisSenderFormDocument {
    $ui=$script:AxisSenderUi
    Reset-AxisSenderDocument
    if($ui.RandomImage.Checked -and ($ui.RandomImageNeedsPick -or !$ui.ImagePath)) {
        $ui.Document=$null
        $path=Get-AxisSenderRandomJpegPath $ui.ImageDirectory $ui.LastRandomImagePath
        Set-AxisSenderImage $path
        $ui.LastRandomImagePath=$path;$ui.RandomImageNeedsPick=$false
    }
    if ($ui.Now.Checked) { $when=[DateTimeOffset]::Now }
    else {
        $local=[DateTime]::SpecifyKind($ui.Timestamp.Value,[DateTimeKind]::Unspecified)
        if ([TimeZoneInfo]::Local.IsInvalidTime($local)) { throw 'This local time is skipped by daylight saving. Choose another time.' }
        if ([TimeZoneInfo]::Local.IsAmbiguousTime($local)) { throw 'This local time occurs twice during daylight saving. Use Now or choose an unambiguous time.' }
        $when=[DateTimeOffset]::new($local,[TimeZoneInfo]::Local.GetUtcOffset($local))
    }
    $ui.Passage=New-AxisSenderPassage -Registration $ui.Registration.Text -Make $ui.Make.Text -Model $ui.Model.Text `
        -Colour $ui.Colour.Text -Timestamp $when -ImagePath $ui.ImagePath `
        -Direction $ui.Direction.SelectedItem.ToString() -VehicleView $ui.VehicleView.SelectedItem.ToString()
    $ui.Document=$ui.Passage.Packets[$ui.PreviewPacket.SelectedIndex]
    Update-AxisSenderPreview
    return $ui.Document
}
function Set-AxisSenderBusy([bool]$Busy) {
    $ui=$script:AxisSenderUi
    $locked=$Busy -or $ui.AutoRunning
    $ui.Connection.Enabled=!$locked;$ui.Vehicle.Enabled=!$locked;$ui.Random.Enabled=!$locked
    $ui.Build.Enabled=!$locked;$ui.Send.Enabled=!$locked;$ui.FullImage.Enabled=!$locked;$ui.PreviewPacket.Enabled=!$locked;$ui.Cancel.Enabled=$Busy
    $ui.Copy.Enabled=!$ui.AutoRunning;$ui.Save.Enabled=!$ui.AutoRunning
    $ui.Auto.Enabled=$ui.AutoRunning -or !$Busy
    $ui.AutoInterval.Enabled = !$locked
    $ui.MixRegistered.Enabled=!$locked -and $ui.RegisteredPlates.Count-gt0
    $ui.MixOffboarded.Enabled=!$locked -and $ui.OffboardedPlates.Count-gt0
}
function Set-AxisSenderRandomFields {
    $u=$script:AxisSenderUi
    if($u.MixRegistered.Checked-and!$u.RegisteredPlates.Count){throw 'No registered plates are available. Import registrations in PlateLog, then download a new Tester.'}
    if($u.MixOffboarded.Checked-and!$u.OffboardedPlates.Count){throw 'No offboarded plates are available. Import No records in PlateLog, then download a new Tester.'}
    $v=Get-AxisSenderRandomVehicle
    $scenarios=@()
    if($u.MixRegistered.Checked){$scenarios+='registered'}
    if($u.MixOffboarded.Checked){$scenarios+='offboarded'}
    $scenarios+='unregistered'
    $scenario=$scenarios[$u.ScenarioIndex%$scenarios.Count]
    $pool=@(if($scenario-eq'registered'){$u.RegisteredPlates}elseif($scenario-eq'offboarded'){$u.OffboardedPlates}else{$u.UnregisteredPlates})
    if($pool.Count){
        $choices=@($pool|Where-Object{$_-ne$u.Registration.Text})
        if(!$choices.Count){$choices=@($pool)}
        $v.Registration=$choices[(Get-Random -Minimum 0 -Maximum $choices.Count)]
    }else{
        while($v.Registration-eq$u.Registration.Text-or$u.RegisteredPlates-contains$v.Registration-or$u.OffboardedPlates-contains$v.Registration){$v=Get-AxisSenderRandomVehicle}
    }
    $u.Registration.Text=$v.Registration;$u.Make.Text=$v.Make;$u.Model.Text=$v.Model;$u.Colour.Text=$v.Colour
    $observation=$(if($u.AutoRunning){Get-AxisSenderObservationChoice $u.ObservationIndex}else{$v})
    $u.Direction.SelectedIndex=$(if($observation.Direction-eq'in'){0}else{1})
    $u.VehicleView.SelectedIndex=$(if($observation.VehicleView-eq'front'){0}else{1})
    $u.Now.Checked=$true;$u.Timestamp.Value=[DateTime]::Now
    $null=New-AxisSenderFormDocument
    $u.ScenarioIndex=($u.ScenarioIndex+1)%$scenarios.Count
    if($u.AutoRunning){$u.ObservationIndex=($u.ObservationIndex+1)%4}
    Set-AxisSenderStatus ($scenario+' sample ready. PlateLog looks up Name and PSF from its import; vehicle details and photo are simulated.')
}
function Update-AxisSenderAutoStatus {
    $u=$script:AxisSenderUi
    $seconds = [int]$u.AutoInterval.Value
    if($u.AutoRunning){
        $detail=$(if($u.Operation){'sending '+$u.Operation.Document.Registration}else{'next in '+[Math]::Ceiling([Math]::Max(0,$u.AutoNextMs-$u.AutoClock.ElapsedMilliseconds)/1000)+' s'})
        $u.AutoStatus.Text = 'Running | every {0} s | {1} passages accepted | {2}' -f $seconds, $u.AutoAccepted, $detail
    }else{
        $pending=$(if($u.Operation){' | waiting for current send'}else{''})
        $u.AutoStatus.Text = '{0} | every {1} s | {2} passages accepted{3}' -f $u.AutoStopReason, $seconds, $u.AutoAccepted, $pending
    }
}
function Stop-AxisSenderAuto([string]$Reason='Stopped') {
    $u=$script:AxisSenderUi
    $u.AutoRunning=$false;$u.AutoClock.Stop();$u.AutoNextMs=0;$u.AutoStopReason=$Reason
    $u.Auto.Text='Start auto-send'
    Set-AxisSenderBusy ([bool]$u.Operation)
    Update-AxisSenderAutoStatus
}
function Get-AxisSenderFormUri {
    $u=$script:AxisSenderUi
    if($u.Pairing){return $u.Pairing.Uri}
    $endpoint=Get-AxisSenderUri $u.Url.Text
    $portText=$u.Port.Text.Trim()
    if($portText -notmatch '^[0-9]{1,5}$' -or [int]$portText -lt 1 -or [int]$portText -gt 65535){
        throw 'Enter a Camera port between 1 and 65535. The default is 8766.'
    }
    $port=[int]$portText
    if($endpoint.OriginalString -match '^https?://[^/]+:[0-9]+/' -and $endpoint.Port -ne $port){
        throw 'The camera endpoint and Camera port field specify different ports. Use the camera port shown in Admin > Axis cameras.'
    }
    $target=[UriBuilder]::new($endpoint)
    $target.Port=$port
    return $target.Uri.AbsoluteUri
}
function Get-AxisSenderFormCredential([string]$TargetUri) {
    $u=$script:AxisSenderUi
    if($u.Pairing){return Get-AxisSenderPairedCredential $u.Pairing $TargetUri}
    if($u.Basic.Checked){
        if(!$u.User.Text -or !$u.Password.Text){throw 'Enter the camera username and password, or turn off HTTP Basic.'}
        return New-AxisSenderCredential $u.User.Text $u.Password.Text
    }
    return $null
}
function Start-AxisSenderPassagePacket([int]$Index) {
    $u=$script:AxisSenderUi;$credential=$null
    try{
        if($u.PassageCancelled){throw 'The passage was cancelled; no follow-up packet was sent.'}
        $targetUri=Get-AxisSenderFormUri
        $credential=Get-AxisSenderFormCredential $targetUri
        $u.Operation=Start-AxisSenderPost -Uri $targetUri -Document $u.Passage.Packets[$Index] -Credential $credential
        $u.PassagePacketIndex=$Index
    }finally{$credential=$null}
}
function Update-AxisSenderPassageResponse([string]$ErrorMessage='') {
    $u=$script:AxisSenderUi
    $last=$(if($u.PassageResults.Count){$u.PassageResults[-1].Reply}else{$null})
    $reply=[ordered]@{passage_id=$u.PassageId;packet_id=$(if($last){$last.packet_id}else{''});duplicate=$false;
        packets=@($u.PassageResults)}
    if($ErrorMessage){$reply.message=$ErrorMessage}
    $u.Response.Text=$reply|ConvertTo-Json -Depth 10
    $u.Tabs.SelectedIndex=1
}
function Send-AxisSenderEvent {
    $u=$script:AxisSenderUi
    if($u.Operation){return $false}
    try{
        $document=New-AxisSenderFormDocument;$u.Tabs.SelectedIndex=0
        $u.PassagePacketIndex=0;$u.PassageResults=@();$u.PassageCancelled=$false;$u.PassageId=''
        Start-AxisSenderPassagePacket 0
        $u.OperationAuto=$u.AutoRunning
        if ($u.AutoRunning) {
            $u.AutoNextMs = $u.AutoClock.ElapsedMilliseconds + ([long]$u.AutoInterval.Value * 1000)
        }
        if($u.RandomImage.Checked){$u.RandomImageNeedsPick=$true}
        Set-AxisSenderBusy $true;Set-AxisSenderStatus ('Sending '+$document.Registration+' | New then Update | one passage...')
        return $true
    }catch{
        $message=$_.Exception.GetBaseException().Message
        if($u.AutoRunning){Stop-AxisSenderAuto 'Stopped - could not send'}
        $u.Response.Text=$message;$u.Tabs.SelectedIndex=1
        Set-AxisSenderStatus $(if($message.Length-gt180){'Could not start sending. See the Response tab for error details.'}else{$message}) -ErrorStatus
        return $false
    }
}
function Send-AxisSenderAutoPass {
    $u=$script:AxisSenderUi
    if(!$u.AutoRunning -or $u.Operation){return}
    try{Set-AxisSenderRandomFields;$null=Send-AxisSenderEvent}
    catch{
        Stop-AxisSenderAuto 'Stopped - check vehicle or image'
        $u.Response.Text=$_.Exception.GetBaseException().Message;$u.Tabs.SelectedIndex=1
        Set-AxisSenderStatus $u.Response.Text -ErrorStatus
    }
    Update-AxisSenderAutoStatus
}
function Start-AxisSenderAuto {
    $u=$script:AxisSenderUi
    if($u.Operation -or $u.AutoRunning){return}
    $u.AutoAccepted=0;$u.AutoRunning=$true;$u.AutoStopReason='';$u.AutoNextMs=0;$u.NextRegistered=$true;$u.ScenarioIndex=0;$u.ObservationIndex=0;$u.AutoClock.Restart()
    $u.Auto.Text='Stop auto-send';Set-AxisSenderBusy $false
    Send-AxisSenderAutoPass
}
function Update-AxisSenderState {
    $u=$script:AxisSenderUi;$clockText=[DateTimeOffset]::Now.ToString('yyyy-MM-dd HH:mm:ss zzz')
    if($u.LastClock-ne$clockText){$u.LastClock=$clockText;$u.Clock.Text='PC clock: '+$clockText;if($u.Now.Checked -and !$u.Operation){$u.Timestamp.Value=[DateTime]::Now}}
    if($u.Operation -and $u.Operation.Task.IsCompleted){
        $operation=$u.Operation;$sendNext=$false
        try{
            $result=Get-AxisSenderPostResult $operation
            $u.PassageResults+=@([pscustomobject]@{State=$operation.Document.Event.carState;Status=$result.Status;
                Accepted=$result.Accepted;Reply=$result.Parsed;Response=$result.Response})
            if(!$result.Accepted){
                if($u.AutoRunning){Stop-AxisSenderAuto ('Stopped - HTTP '+$result.Status)}
                $hint=switch($result.Status){401{'Check the camera credentials.'}403{'Check that the camera is enabled in Admin.'}404{'Check the camera ID and camera listener port.'}413{'Choose a smaller JPEG.'}default{'Check the Response tab.'}}
                $message='Passage incomplete (HTTP '+$result.Status+'). '+$hint+' Accepted packets may already be logged; no retry.'
                Update-AxisSenderPassageResponse $message;Set-AxisSenderStatus $message -ErrorStatus
            }else{
                if($result.Parsed.passage_id-isnot[string]-or!$result.Parsed.passage_id-or
                   $result.Parsed.packet_id-isnot[string]-or!$result.Parsed.packet_id-or
                   $result.Parsed.duplicate-isnot[bool]-or$result.Parsed.duplicate){throw 'A fresh, non-duplicate packet acceptance was not confirmed.'}
                if($u.PassagePacketIndex-eq0){$u.PassageId=$result.Parsed.passage_id}
                elseif($result.Parsed.passage_id-cne$u.PassageId-or
                       $u.PassageResults[0].Reply.packet_id-ceq$result.Parsed.packet_id){throw 'The Update was not confirmed as a distinct packet in the same passage.'}
                Update-AxisSenderPassageResponse
                if($u.PassageCancelled-or$operation.Cancellation.IsCancellationRequested){
                    $message='Passage cancelled. Accepted packets may already be logged; no follow-up or retry.'
                    Update-AxisSenderPassageResponse $message;Set-AxisSenderStatus $message -ErrorStatus
                }elseif($u.PassagePacketIndex-lt$u.Passage.Packets.Count-1){
                    $sendNext=$true
                }else{
                    if($u.OperationAuto){$u.AutoAccepted++}
                    Set-AxisSenderStatus ($result.Registration+': 1 passage accepted | 2 packets | passage '+$u.PassageId)
                }
            }
        }catch{
            if(Test-AxisSenderCertificateRejection $_.Exception){
                if($u.AutoRunning){Stop-AxisSenderAuto 'Stopped - HTTPS certificate rejected'}
                $receipt=if($u.PassageId){'New was accepted. Update was not sent.'}else{'No packet was sent.'}
                $hint='Check that Windows trusts the certificate, it is current, and it matches the server name or IP. Reopen Tester after updating trust.'
                Update-AxisSenderPassageResponse ('HTTPS certificate rejected. '+$receipt+' '+$hint)
                Set-AxisSenderStatus ('HTTPS certificate rejected. '+$receipt+' See the Response tab.') -ErrorStatus
            }else{
                if($u.AutoRunning){Stop-AxisSenderAuto 'Stopped - send unconfirmed'}
                $message='Passage not fully confirmed. '+$_.Exception.GetBaseException().Message+' Delivery may already have occurred; no retry.'
                Update-AxisSenderPassageResponse $message;Set-AxisSenderStatus $message -ErrorStatus
            }
        }finally{Close-AxisSenderPost $operation;$u.Operation=$null}
        if($sendNext){
            try{
                Start-AxisSenderPassagePacket ($u.PassagePacketIndex+1)
                Set-AxisSenderStatus ($u.Passage.Registration+': New accepted; sending Update for the same passage...')
            }catch{
                if($u.AutoRunning){Stop-AxisSenderAuto 'Stopped - follow-up unconfirmed'}
                $message='Partial passage: New was accepted but Update could not start. '+$_.Exception.GetBaseException().Message+' No retry.'
                Update-AxisSenderPassageResponse $message;Set-AxisSenderStatus $message -ErrorStatus
            }
        }
        if(!$u.Operation){
            $u.OperationAuto=$false;Set-AxisSenderBusy $false
            if ($u.AutoRunning -and $u.AutoClock.ElapsedMilliseconds -ge $u.AutoNextMs) {
                $u.AutoNextMs = $u.AutoClock.ElapsedMilliseconds + ([long]$u.AutoInterval.Value * 1000)
            }
        }
    }
    if($u.AutoRunning -and !$u.Operation -and $u.AutoClock.ElapsedMilliseconds-ge$u.AutoNextMs){Send-AxisSenderAutoPass}
    Update-AxisSenderAutoStatus
}
function New-AxisSenderWindow([string]$ReceiverUri, $Pairing=$null, [ValidateRange(1, 3600)][int]$AutoSendSeconds=5) {
    $ui=[pscustomobject]@{Form=$null;Document=$null;Passage=$null;Operation=$null;ImagePath='';LastClock='';Fields=@{};
        ImageDirectory=(Join-Path $PSScriptRoot 'VehicleImages');LastRandomImagePath='';RandomImageNeedsPick=$false;
        AutoRunning=$false;AutoAccepted=0;AutoNextMs=[long]0;AutoClock=[Diagnostics.Stopwatch]::new();AutoStopReason='Stopped';OperationAuto=$false;
        RegisteredPlates=@($Pairing.RegisteredPlates|Where-Object{$_});NextRegistered=$true;ScenarioIndex=0;ObservationIndex=0;
        PassagePacketIndex=0;PassageResults=@();PassageCancelled=$false;PassageId='';
        OffboardedPlates=@($Pairing.OffboardedPlates|Where-Object{$_});UnregisteredPlates=@($Pairing.UnregisteredPlates|Where-Object{$_})}
    $script:AxisSenderUi=$ui
    $ui|Add-Member Pairing $Pairing
    $form=[Windows.Forms.Form]::new();$ui.Form=$form
    $form.Text=$(if($Pairing){'PlateLog Tester'}else{'PlateLog - AXIS event sender'});$form.StartPosition='CenterScreen';$form.Size=[Drawing.Size]::new(1080,858)
    $form.MinimumSize=[Drawing.Size]::new(900,680);$form.Font=[Drawing.Font]::new('Segoe UI',9.5);$form.AutoScaleMode='Dpi'
    $form.BackColor=[Drawing.Color]::FromArgb(244,247,250)
    $tips=[Windows.Forms.ToolTip]::new();$tips.AutoPopDelay=15000;$tips.InitialDelay=400;$ui|Add-Member Tips $tips
    $root=[Windows.Forms.TableLayoutPanel]::new();$root.Dock='Fill';$root.Padding=[Windows.Forms.Padding]::new(16);$root.ColumnCount=1;$root.RowCount=4
    foreach($style in @([Windows.Forms.RowStyle]::new('Absolute',54),[Windows.Forms.RowStyle]::new('AutoSize'),[Windows.Forms.RowStyle]::new('Percent',100),[Windows.Forms.RowStyle]::new('AutoSize'))){[void]$root.RowStyles.Add($style)}
    $form.Controls.Add($root)
    $heading=[Windows.Forms.Label]::new();$heading.Dock='Fill';$heading.Text="AXIS event sender`nBuild a simulated vehicle pass, inspect the JSON, then send it to PlateLog."
    $heading.Font=[Drawing.Font]::new('Segoe UI',11);$heading.ForeColor=[Drawing.Color]::FromArgb(29,68,89);$root.Controls.Add($heading,0,0)
    $connection=[Windows.Forms.GroupBox]::new();$connection.Text='Camera receiver';$connection.Dock='Fill';$connection.AutoSize=$true
    $connection.AutoSizeMode='GrowAndShrink';$connection.Padding=[Windows.Forms.Padding]::new(12,10,12,8);$ui|Add-Member Connection $connection
    $grid=[Windows.Forms.TableLayoutPanel]::new();$grid.Dock='Fill';$grid.AutoSize=$true;$grid.AutoSizeMode='GrowAndShrink'
    $grid.ColumnCount=4;$grid.RowCount=$(if($Pairing){2}else{4})
    foreach($style in @([Windows.Forms.ColumnStyle]::new('AutoSize'),[Windows.Forms.ColumnStyle]::new('Percent',50),[Windows.Forms.ColumnStyle]::new('AutoSize'),[Windows.Forms.ColumnStyle]::new('Percent',50))){[void]$grid.ColumnStyles.Add($style)}
    for($row=0;$row-lt$grid.RowCount;$row++){[void]$grid.RowStyles.Add([Windows.Forms.RowStyle]::new('AutoSize'))}
    $receiver=Get-AxisSenderUri $(if($Pairing){$Pairing.Uri}else{$ReceiverUri})
    $endpoint=$receiver.Scheme+'://'+$receiver.Host
    $portValue=8766
    if($Pairing -or $receiver.OriginalString -match '^https?://[^/]+:[0-9]+/'){$portValue=$receiver.Port}
    $urlLabel=$(if($Pairing){'PlateLog server'}else{'Camera endpoint'})
    $url=New-AxisSenderText $(if($Pairing){$endpoint}else{$endpoint+$receiver.AbsolutePath})
    $url.AccessibleName=$urlLabel;$url.ReadOnly=[bool]$Pairing;$ui|Add-Member Url $url
    $grid.Controls.Add((New-AxisSenderLabel $urlLabel),0,0);$grid.Controls.Add($url,1,0)
    if($portValue-lt1){throw 'Camera port must be between 1 and 65535.'}
    $port=New-AxisSenderText ([string]$portValue);$port.ReadOnly=[bool]$Pairing;$port.Dock='None'
    $port.AccessibleName='Camera port';$port.Width=86;$port.Anchor='Left';$ui|Add-Member Port $port
    $portLabel=New-AxisSenderLabel 'Camera port';$portLabel.Margin=[Windows.Forms.Padding]::new(12,7,8,4)
    $grid.Controls.Add($portLabel,2,0);$grid.Controls.Add($port,3,0)
    $portTip='Default camera HTTPS port: 8766. Use the listener port from Admin > Axis cameras.'
    $tips.SetToolTip($portLabel,$portTip);$tips.SetToolTip($port,$portTip)
    $basic=[Windows.Forms.CheckBox]::new();$basic.Text='Use HTTP Basic camera credentials';$basic.AutoSize=$true;$basic.Anchor='Left';$ui|Add-Member Basic $basic
    $user=New-AxisSenderText;$ui|Add-Member User $user
    $password=New-AxisSenderText;$password.UseSystemPasswordChar=$true;$ui|Add-Member Password $password
    $user.Enabled=$false;$password.Enabled=$false
    $tips.SetToolTip($basic,'Enable if this camera is configured for HTTP Basic in PlateLog. Credentials require HTTPS and are never saved or included in the JSON.')
    $tips.SetToolTip($user,'Camera username from Admin > Axis cameras. This is separate from Windows, staff and website Admin sign-in.')
    $connection.Controls.Add($grid);$root.Controls.Add($connection,0,1)
    if($Pairing) {
        $connection.Text='PlateLog connection - configured automatically'
        $grid.ColumnStyles[1].Width=100;$grid.ColumnStyles[3].SizeType='AutoSize'
        $pairedNote=New-AxisSenderLabel 'Tester (built in). No credentials to enter. HTTPS uses Windows certificate trust.'
        $grid.Controls.Add($pairedNote,0,1);$grid.SetColumnSpan($pairedNote,4)
        $tips.SetToolTip($url,'This sender uses the server from Admin > Axis cameras > Download Tester. Download a new Tester to change the server or port.')
    } else {
        $tips.SetToolTip($url,'Enter the camera POST address and event path from Admin > Axis cameras. Set its port in Camera port.')
        $grid.Controls.Add($basic,0,1);$grid.SetColumnSpan($basic,4)
        $grid.Controls.Add((New-AxisSenderLabel 'Username'),0,2);$grid.Controls.Add($user,1,2)
        $passwordLabel=New-AxisSenderLabel 'Password';$passwordLabel.Margin=[Windows.Forms.Padding]::new(12,7,8,4)
        $grid.Controls.Add($passwordLabel,2,2);$grid.Controls.Add($password,3,2)
        $note=New-AxisSenderLabel 'HTTPS uses Windows certificate trust.';$grid.Controls.Add($note,0,3);$grid.SetColumnSpan($note,4)
    }
    $body=[Windows.Forms.TableLayoutPanel]::new();$body.Dock='Fill';$body.ColumnCount=2;$body.RowCount=1
    [void]$body.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Absolute',390));[void]$body.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Percent',100))
    $vehicle=[Windows.Forms.GroupBox]::new();$vehicle.Text='Vehicle pass';$vehicle.Dock='Fill';$vehicle.Padding=[Windows.Forms.Padding]::new(12,24,12,12);$vehicle.Margin=[Windows.Forms.Padding]::new(0,8,12,0);$ui|Add-Member Vehicle $vehicle
    $fields=[Windows.Forms.TableLayoutPanel]::new();$fields.Dock='Top';$fields.ColumnCount=2;$fields.RowCount=13;$fields.Height=512
    foreach($height in @(32,32,32,32,32,32,28,32,28,28,42,112,50)){[void]$fields.RowStyles.Add([Windows.Forms.RowStyle]::new('Absolute',$height))}
    [void]$fields.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Absolute',92));[void]$fields.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Percent',100))
    foreach($item in @(@('Registration','L19MXB'),@('Make','Subaru'),@('Model','WRX Sportswagon'),@('Colour','Black'))){
        $control=New-AxisSenderText $item[1];$ui|Add-Member $item[0] $control;$ui.Fields[$item[0]]=$control
        Add-AxisSenderRow $fields $item[0] $control ($ui.Fields.Count-1)
    }
    $ui.Registration.CharacterCasing='Upper';$ui.Registration.MaxLength=32
    foreach($control in @($ui.Make,$ui.Model,$ui.Colour)){$control.MaxLength=128}
    $tips.SetToolTip($ui.Registration,'Required. Spaces and hyphens are removed. Registered/unregistered status is determined by PlateLog''s imported vehicle list, not this sender.')
    $direction=[Windows.Forms.ComboBox]::new();$direction.DropDownStyle='DropDownList';$direction.Dock='Fill';[void]$direction.Items.AddRange(@('In','Out'));$direction.SelectedIndex=0;$ui|Add-Member Direction $direction
    Add-AxisSenderRow $fields 'Direction' $direction 4
    $vehicleView=[Windows.Forms.ComboBox]::new();$vehicleView.DropDownStyle='DropDownList';$vehicleView.Dock='Fill';[void]$vehicleView.Items.AddRange(@('Front','Rear'));$vehicleView.SelectedIndex=0;$ui|Add-Member VehicleView $vehicleView
    Add-AxisSenderRow $fields 'View' $vehicleView 5
    $tips.SetToolTip($direction,'The selected In or Out is sent in the Update packet. New starts Unknown, as on a real camera. Movement is independent of Front or Rear view.')
    $tips.SetToolTip($vehicleView,'Which end of the vehicle the camera sees. This is independent of movement direction; In + Rear and Out + Front are valid test combinations.')
    $now=[Windows.Forms.CheckBox]::new();$now.Text='Use current time when sending';$now.Checked=$true;$now.AutoSize=$true;$ui|Add-Member Now $now
    $fields.Controls.Add($now,0,6);$fields.SetColumnSpan($now,2)
    $picker=[Windows.Forms.DateTimePicker]::new();$picker.Format='Custom';$picker.CustomFormat='yyyy-MM-dd HH:mm:ss';$picker.ShowUpDown=$true;$picker.Dock='Fill';$picker.Enabled=$false;$picker.MinDate=[datetime]'1970-01-01';$ui|Add-Member Timestamp $picker
    Add-AxisSenderRow $fields 'Timestamp' $picker 7
    $tips.SetToolTip($picker,'Windows local time. The payload sends UTC epoch milliseconds. Turn off current time to send a historical event.')
    $zone=New-AxisSenderLabel ('Windows local: '+[TimeZoneInfo]::Local.Id+' (UTC'+[DateTimeOffset]::Now.ToString('zzz')+')');$zone.MaximumSize=[Drawing.Size]::new(340,0);$fields.Controls.Add($zone,0,8);$fields.SetColumnSpan($zone,2)
    $imagePanel=[Windows.Forms.TableLayoutPanel]::new();$imagePanel.Dock='Fill';$imagePanel.ColumnCount=2;$imagePanel.RowCount=3
    [void]$imagePanel.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Absolute',124));[void]$imagePanel.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Percent',100))
    $picture=[Windows.Forms.PictureBox]::new();$picture.Dock='Fill';$picture.SizeMode='Zoom';$picture.BackColor=[Drawing.Color]::FromArgb(225,232,238);$picture.MinimumSize=[Drawing.Size]::new(110,82);$ui|Add-Member Picture $picture
    $imagePanel.Controls.Add($picture,0,0);$imagePanel.SetRowSpan($picture,3)
    $imageName=New-AxisSenderLabel 'No image selected';$imageName.MaximumSize=[Drawing.Size]::new(200,0);$ui|Add-Member ImageName $imageName;$imagePanel.Controls.Add($imageName,1,0)
    $browse=[Windows.Forms.Button]::new();$browse.Text='Choose JPEG...';$browse.AutoSize=$true;$ui|Add-Member Browse $browse;$imagePanel.Controls.Add($browse,1,1)
    $clear=[Windows.Forms.Button]::new();$clear.Text='Remove image';$clear.AutoSize=$true;$ui|Add-Member Clear $clear;$imagePanel.Controls.Add($clear,1,2)
    $tips.SetToolTip($browse,'Optional JPEG: maximum 3 MB and 12 megapixels. The original image bytes are embedded in ImageArray.BinaryImage; PlateLog never fetches an image URL.')
    $randomImage=[Windows.Forms.CheckBox]::new();$randomImage.Text='Attach a random JPG';$randomImage.AutoSize=$true;$ui|Add-Member RandomImage $randomImage
    $fields.Controls.Add($randomImage,0,9);$fields.SetColumnSpan($randomImage,2)
    $folderPanel=[Windows.Forms.TableLayoutPanel]::new();$folderPanel.Dock='Fill';$folderPanel.ColumnCount=2;$folderPanel.RowCount=1
    [void]$folderPanel.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Absolute',130));[void]$folderPanel.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Percent',100))
    $folder=[Windows.Forms.Button]::new();$folder.Text='Choose folder...';$folder.AutoSize=$true;$folder.Enabled=$false;$ui|Add-Member ImageFolderButton $folder;$folderPanel.Controls.Add($folder,0,0)
    $folderName=New-AxisSenderLabel '10 bundled vehicle images';$folderName.MaximumSize=[Drawing.Size]::new(208,0);$ui|Add-Member ImageFolderName $folderName;$folderPanel.Controls.Add($folderName,1,0)
    $fields.Controls.Add($folderPanel,0,10);$fields.SetColumnSpan($folderPanel,2)
    $tips.SetToolTip($randomImage,'Choose a random JPG from the image folder for each new event. Preview shows the selected photo and sending keeps that photo. After a send, the next event chooses another. Vehicle fields are unchanged.')
    $tips.SetToolTip($folder,'Use the ten bundled blank-plate vehicle images, or choose your own folder of JPG/JPEG files. Subfolders are not searched.')
    $tips.SetToolTip($folderName,$ui.ImageDirectory)
    $fields.Controls.Add($imagePanel,0,11);$fields.SetColumnSpan($imagePanel,2)
    $info=New-AxisSenderLabel 'Send passage posts New, then Update, for one vehicle. The optional image is attached only to New.';$info.MaximumSize=[Drawing.Size]::new(340,0);$fields.Controls.Add($info,0,12);$fields.SetColumnSpan($info,2)
    $vehicleScroll=[Windows.Forms.Panel]::new();$vehicleScroll.Dock='Fill';$vehicleScroll.AutoScroll=$true;$vehicleScroll.Controls.Add($fields)
    $vehicle.Controls.Add($vehicleScroll);$body.Controls.Add($vehicle,0,0)
    $right=[Windows.Forms.TableLayoutPanel]::new();$right.Dock='Fill';$right.ColumnCount=1;$right.RowCount=4;$right.Margin=[Windows.Forms.Padding]::new(0,8,0,0)
    [void]$right.RowStyles.Add([Windows.Forms.RowStyle]::new('AutoSize'));[void]$right.RowStyles.Add([Windows.Forms.RowStyle]::new('Absolute',76));[void]$right.RowStyles.Add([Windows.Forms.RowStyle]::new('Percent',100));[void]$right.RowStyles.Add([Windows.Forms.RowStyle]::new('Absolute',52))
    $previewControls=[Windows.Forms.FlowLayoutPanel]::new();$previewControls.Dock='Fill';$previewControls.AutoSize=$true
    $previewControls.AutoSizeMode='GrowAndShrink';$previewControls.WrapContents=$true
    $full=[Windows.Forms.CheckBox]::new();$full.Text='Show image base64';$full.AutoSize=$true;$full.Anchor='Left'
    $full.Margin=[Windows.Forms.Padding]::new(3,6,12,6);$ui|Add-Member FullImage $full;$previewControls.Controls.Add($full)
    $previewControls.Controls.Add((New-AxisSenderLabel 'Preview packet'))
    $previewPacket=[Windows.Forms.ComboBox]::new();$previewPacket.DropDownStyle='DropDownList';$previewPacket.Width=112;$previewPacket.Anchor='Left'
    $previewPacket.AccessibleName='Preview packet';[void]$previewPacket.Items.AddRange(@('New','Update'));$previewPacket.SelectedIndex=0
    $ui|Add-Member PreviewPacket $previewPacket;$previewControls.Controls.Add($previewPacket)
    $tips.SetToolTip($previewPacket,'Inspect either valid AXIS JSON packet. Copy JSON and Save JSON use this selected packet. Send passage always posts both, sequentially; only New carries the image.')
    $right.Controls.Add($previewControls,0,0)
    $mixPanel=[Windows.Forms.TableLayoutPanel]::new();$mixPanel.Dock='Fill';$mixPanel.ColumnCount=2;$mixPanel.RowCount=2
    [void]$mixPanel.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('AutoSize'));[void]$mixPanel.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Percent',100))
    [void]$mixPanel.RowStyles.Add([Windows.Forms.RowStyle]::new('Percent',50));[void]$mixPanel.RowStyles.Add([Windows.Forms.RowStyle]::new('Percent',50))
    $mix=[Windows.Forms.CheckBox]::new();$mix.Text='Mix in registered plates';$mix.AutoSize=$true;$mix.Enabled=$ui.RegisteredPlates.Count-gt0;$ui|Add-Member MixRegistered $mix;$mixPanel.Controls.Add($mix,0,0)
    $available=New-AxisSenderLabel $(if($ui.RegisteredPlates.Count){'{0} imported plates in this download' -f $ui.RegisteredPlates.Count}else{'None available - import vehicles, then download Tester again.'})
    $available.AutoSize=$false;$available.AutoEllipsis=$true;$available.Dock='Fill';$ui|Add-Member RegisteredAvailability $available;$mixPanel.Controls.Add($available,1,0)
    $offboarded=[Windows.Forms.CheckBox]::new();$offboarded.Text='Include offboarded vehicles';$offboarded.AutoSize=$true;$offboarded.Enabled=$ui.OffboardedPlates.Count-gt0;$ui|Add-Member MixOffboarded $offboarded;$mixPanel.Controls.Add($offboarded,0,1)
    $offAvailable=New-AxisSenderLabel $(if($ui.OffboardedPlates.Count){'{0} offboarded plates in this download' -f $ui.OffboardedPlates.Count}else{'None available - import No records, then download Tester again.'})
    $offAvailable.AutoSize=$false;$offAvailable.AutoEllipsis=$true;$offAvailable.Dock='Fill';$mixPanel.Controls.Add($offAvailable,1,1)
    $tips.SetToolTip($offboarded,'Include plates from No rows. With both options selected the tester cycles registered, offboarded, then unknown. Name and PSF are looked up on the server. Download again after import changes.')
    $offboarded.add_CheckedChanged({$script:AxisSenderUi.ScenarioIndex=0;Reset-AxisSenderDocument})
    $mix.add_CheckedChanged({$script:AxisSenderUi.ScenarioIndex=0})
    $tips.SetToolTip($mix,'Alternate an imported registered plate and a generated plate when using Random vehicle or auto-send. Requires registrations in the Admin-downloaded Tester. This is a snapshot: download again after the imported list changes. Make, model, colour and photos remain simulated. Stop auto-send to change this option.')
    $tips.SetToolTip($available,$available.Text+' The Tester includes at most 100 real plates from the imported registration list, not plates from the passage log. Download again after changing the list.')
    $right.Controls.Add($mixPanel,0,1)
    $tabs=[Windows.Forms.TabControl]::new();$tabs.Dock='Fill';$ui|Add-Member Tabs $tabs
    foreach($tabName in @('Payload','Response')){
        $tab=[Windows.Forms.TabPage]::new($tabName);$text=[Windows.Forms.TextBox]::new();$text.Multiline=$true;$text.ReadOnly=$true;$text.ScrollBars='Both';$text.WordWrap=$false;$text.Dock='Fill';$text.Font=[Drawing.Font]::new('Consolas',9)
        $tab.Controls.Add($text);$tabs.TabPages.Add($tab);$ui|Add-Member $(if($tabName-eq'Payload'){'Preview'}else{'Response'}) $text
    }
    $right.Controls.Add($tabs,0,2);$previewNote=New-AxisSenderLabel 'Preview the payload before sending.'
    $previewNote.AutoSize=$false;$previewNote.Dock='Fill';$ui|Add-Member PreviewNote $previewNote;$right.Controls.Add($previewNote,0,3)
    $body.Controls.Add($right,1,0);$root.Controls.Add($body,0,2)
    $footer=[Windows.Forms.TableLayoutPanel]::new();$footer.Dock='Fill';$footer.ColumnCount=1;$footer.RowCount=4;$footer.AutoSize=$true
    for($row=0;$row-lt$footer.RowCount;$row++){[void]$footer.RowStyles.Add([Windows.Forms.RowStyle]::new('AutoSize'))}
    $buttons=[Windows.Forms.FlowLayoutPanel]::new();$buttons.Dock='Fill';$buttons.AutoSize=$true;$buttons.AutoSizeMode='GrowAndShrink'
    foreach($item in @(@('Random','Random vehicle'),@('Build','Preview payload'),@('Copy','Copy JSON'),@('Save','Save JSON...'),@('Send','Send passage'),@('Cancel','Cancel send'))){
        $button=[Windows.Forms.Button]::new();$button.Text=$item[1];$button.AutoSize=$true;$button.Padding=[Windows.Forms.Padding]::new(9,4,9,4);$ui|Add-Member $item[0] $button;$buttons.Controls.Add($button)
    }
    $ui.Send.BackColor=[Drawing.Color]::FromArgb(29,87,132);$ui.Send.ForeColor=[Drawing.Color]::White;$ui.Send.FlatStyle='Flat';$ui.Cancel.Enabled=$false
    $tips.SetToolTip($ui.Random,'Fills a random registration, matching make/model, colour, independent Direction and View, and current timestamp. Edit any field before sending. This button sends nothing.')
    $tips.SetToolTip($ui.Send,$(if($Pairing){'Send one simulated passage through Tester using New then Update. A Live Tester only rule, or All cameras with Include Tester selected, can operate outputs or send email. Rejected, cancelled or unconfirmed packets stop follow-ups; there are no automatic retries.'}else{'Send one simulated passage using New then Update. Enabled live alarm rules on ordinary cameras can run for test events. Rejected, cancelled or unconfirmed packets stop follow-ups; there are no automatic retries.'}))
    $tips.SetToolTip($ui.Copy,'Copy the full JSON, including the image if selected. Camera credentials are never included.')
    $footer.Controls.Add($buttons,0,0)
    $autoPanel=[Windows.Forms.FlowLayoutPanel]::new();$autoPanel.Dock='Fill';$autoPanel.AutoSize=$true;$autoPanel.AutoSizeMode='GrowAndShrink'
    $auto=[Windows.Forms.Button]::new();$auto.Text='Start auto-send';$auto.AutoSize=$true;$auto.Padding=[Windows.Forms.Padding]::new(9,4,9,4);$ui|Add-Member Auto $auto;$autoPanel.Controls.Add($auto)
    $autoPanel.Controls.Add((New-AxisSenderLabel 'Interval (seconds)'))
    $autoInterval = [Windows.Forms.NumericUpDown]::new()
    $autoInterval.AccessibleName = 'Auto-send interval in seconds'
    $autoInterval.Minimum = 1
    $autoInterval.Maximum = 3600
    $autoInterval.Value = $AutoSendSeconds
    $autoInterval.Width = 65
    $autoInterval.Margin = [Windows.Forms.Padding]::new(0, 5, 8, 3)
    $ui | Add-Member AutoInterval $autoInterval
    $autoPanel.Controls.Add($autoInterval)
    $autoStatus=New-AxisSenderLabel '';$ui|Add-Member AutoStatus $autoStatus;$autoPanel.Controls.Add($autoStatus);$footer.Controls.Add($autoPanel,0,1)
    $tips.SetToolTip($autoInterval, 'Set the number of seconds between passages (1 to 3600). Stop auto-send to change the interval.')
    $tips.SetToolTip($auto,'Send one random passage now, then at the selected interval. Direction/View cycles In+Front, Out+Rear, In+Rear, Out+Front independently of registered/offboarded/unregistered. Each passage uses New then Update and one optional photo. Stop allows the current passage to finish; Cancel prevents unsent follow-ups. Errors stop auto-send; requests never overlap or catch up in a burst.')
    $tips.SetToolTip($autoStatus,'Accepted counts fully confirmed passages, not individual packets. Registered/unregistered status comes from the imported list. Live alarm rules that include Tester can operate outputs or send email.')
    $status=New-AxisSenderLabel 'Ready. No event has been sent.';$status.MaximumSize=[Drawing.Size]::new(1000,0);$ui|Add-Member Status $status;$footer.Controls.Add($status,0,2)
    $clock=New-AxisSenderLabel ('PC clock: '+[DateTimeOffset]::Now.ToString('yyyy-MM-dd HH:mm:ss zzz'));$ui|Add-Member Clock $clock;$footer.Controls.Add($clock,0,3);$root.Controls.Add($footer,0,3)
    $basic.Add_CheckedChanged({$u=$script:AxisSenderUi;$u.User.Enabled=$u.Basic.Checked;$u.Password.Enabled=$u.Basic.Checked})
    $now.Add_CheckedChanged({$u=$script:AxisSenderUi;$u.Timestamp.Enabled=!$u.Now.Checked})
    foreach($fieldControl in @($ui.Registration,$ui.Make,$ui.Model,$ui.Colour)){
        $fieldControl.Add_TextChanged({$u=$script:AxisSenderUi;if(!$u.Operation){Reset-AxisSenderDocument}})
    }
    foreach($choice in @($direction,$vehicleView)){$choice.Add_SelectedIndexChanged({$u=$script:AxisSenderUi;if(!$u.Operation){Reset-AxisSenderDocument}})}
    $previewPacket.Add_SelectedIndexChanged({$u=$script:AxisSenderUi;if($u.Passage){$u.Document=$u.Passage.Packets[$u.PreviewPacket.SelectedIndex];Update-AxisSenderPreview}})
    $now.Add_CheckedChanged({Reset-AxisSenderDocument 'Timestamp changed. Preview or Send to build the updated payload.'})
    $picker.Add_ValueChanged({$u=$script:AxisSenderUi;if(!$u.Now.Checked -and !$u.Operation){Reset-AxisSenderDocument 'Timestamp changed. Preview or Send to build the updated payload.'}})
    $full.Add_CheckedChanged({try{Update-AxisSenderPreview}catch{Set-AxisSenderStatus $_.Exception.Message -ErrorStatus}})
    $mix.Add_CheckedChanged({$script:AxisSenderUi.NextRegistered=$true})
    $ui.Random.Add_Click({try{Set-AxisSenderRandomFields}catch{Set-AxisSenderStatus $_.Exception.GetBaseException().Message -ErrorStatus}})
    $randomImage.Add_CheckedChanged({
        $u=$script:AxisSenderUi;Clear-AxisSenderImage;$u.RandomImageNeedsPick=$u.RandomImage.Checked
        $u.ImageFolderButton.Enabled=$u.RandomImage.Checked;$u.Browse.Enabled=!$u.RandomImage.Checked
        Set-AxisSenderStatus $(if($u.RandomImage.Checked){'Random image enabled. Preview or Send to select a JPG.'}else{'Random image disabled. Choose a JPEG manually or send without a photo.'})
    })
    $folder.Add_Click({
        $dialog=[Windows.Forms.FolderBrowserDialog]::new();$dialog.Description='Choose a folder containing JPG or JPEG images';$dialog.ShowNewFolderButton=$false;$dialog.SelectedPath=$script:AxisSenderUi.ImageDirectory
        try { if($dialog.ShowDialog($script:AxisSenderUi.Form)-eq'OK') {
            $files=@(Get-AxisSenderJpegFiles $dialog.SelectedPath)
            $u=$script:AxisSenderUi;$u.ImageDirectory=$dialog.SelectedPath;$u.ImageFolderName.Text=('{0} JPG/JPEG files' -f $files.Count)
            $u.Tips.SetToolTip($u.ImageFolderName,$u.ImageDirectory);Clear-AxisSenderImage;$u.RandomImageNeedsPick=$true
            Set-AxisSenderStatus 'Image folder selected. Preview or Send to select a random JPG.'
        } } catch { Set-AxisSenderStatus $_.Exception.GetBaseException().Message -ErrorStatus } finally { $dialog.Dispose() }
    })
    $ui.Build.Add_Click({try{$null=New-AxisSenderFormDocument;$script:AxisSenderUi.Tabs.SelectedIndex=0;Set-AxisSenderStatus 'Preview ready. Current time will be refreshed on Send.'}catch{Set-AxisSenderStatus $_.Exception.Message -ErrorStatus}})
    $ui.Copy.Add_Click({try{if(!$script:AxisSenderUi.Document){$null=New-AxisSenderFormDocument};[Windows.Forms.Clipboard]::SetText($script:AxisSenderUi.Document.Json);Set-AxisSenderStatus 'Selected packet JSON copied; credentials are excluded.'}catch{Set-AxisSenderStatus $_.Exception.Message -ErrorStatus}})
    $ui.Save.Add_Click({
        $dialog=[Windows.Forms.SaveFileDialog]::new()
        try{if(!$script:AxisSenderUi.Document){$null=New-AxisSenderFormDocument};$dialog.Filter='AXIS event JSON (*.json)|*.json';$dialog.FileName='axis-event-'+$script:AxisSenderUi.Document.Registration+'.json'
            if($dialog.ShowDialog($script:AxisSenderUi.Form)-eq'OK'){[IO.File]::WriteAllBytes($dialog.FileName,$script:AxisSenderUi.Document.Body);Set-AxisSenderStatus 'Selected packet JSON saved. New contains the selected image; Update has no image. Credentials are excluded.'}
        }catch{Set-AxisSenderStatus $_.Exception.Message -ErrorStatus}finally{$dialog.Dispose()}
    })
    $browse.Add_Click({
        $dialog=[Windows.Forms.OpenFileDialog]::new();$dialog.Filter='JPEG images (*.jpg;*.jpeg)|*.jpg;*.jpeg';$dialog.Title='Choose the vehicle image'
        try{if($dialog.ShowDialog($script:AxisSenderUi.Form)-eq'OK'){
            Set-AxisSenderImage $dialog.FileName
            Set-AxisSenderStatus 'JPEG selected. Preview or Send to include this photo.'
        }}catch{Set-AxisSenderStatus $_.Exception.Message -ErrorStatus}finally{$dialog.Dispose()}
    })
    $clear.Add_Click({$script:AxisSenderUi.RandomImage.Checked=$false;Clear-AxisSenderImage;Set-AxisSenderStatus 'The next event will be sent without an image.'})
    $ui.Send.Add_Click({$null=Send-AxisSenderEvent})
    $auto.Add_Click({if($script:AxisSenderUi.AutoRunning){Stop-AxisSenderAuto}else{Start-AxisSenderAuto}})
    $autoInterval.Add_ValueChanged({Update-AxisSenderAutoStatus})
    $ui.Cancel.Add_Click({if($script:AxisSenderUi.Operation){$script:AxisSenderUi.PassageCancelled=$true;if($script:AxisSenderUi.AutoRunning){Stop-AxisSenderAuto 'Stopped - cancelled'};$script:AxisSenderUi.Operation.Cancellation.Cancel();Set-AxisSenderStatus 'Cancellation requested. Delivery may already have occurred; unsent follow-up packets will not start. Check PlateLog before sending again.'}})
    $timer=[Windows.Forms.Timer]::new();$timer.Interval=200;$ui|Add-Member Timer $timer
    $timer.Add_Tick({Update-AxisSenderState})
    $form.Add_FormClosed({$u=$script:AxisSenderUi;$u.PassageCancelled=$true;$u.AutoRunning=$false;$u.AutoClock.Stop();$u.Timer.Stop();Close-AxisSenderPost $u.Operation;if($u.Picture.Image){$u.Picture.Image.Dispose()};$u.Timer.Dispose();$u.Tips.Dispose()})
    $timer.Start()
    $null=New-AxisSenderFormDocument
    Update-AxisSenderAutoStatus
    return $ui
}

if (!$NoShow) {
    $pairing=Get-AxisSenderPairing $ConnectionFile
    if($pairing) {
        if($Uri -and ![string]::Equals((Get-AxisSenderUri $Uri).AbsoluteUri,$pairing.Uri,[StringComparison]::Ordinal)) { throw 'This Tester is paired with a fixed PlateLog endpoint. Download a new Tester to change servers.' }
        $Uri=$pairing.Uri
    } elseif(!$Uri) { $Uri='https://platelog.example.internal:8766/api/axis/platelog-tester/events' }
    $sender=New-AxisSenderWindow $Uri $pairing -AutoSendSeconds $AutoSendSeconds
    try {
        if ($RenderPath) {
            $sender.Form.Show();[Windows.Forms.Application]::DoEvents()
            $bitmap=[Drawing.Bitmap]::new($sender.Form.Width,$sender.Form.Height)
            try{$sender.Form.DrawToBitmap($bitmap,[Drawing.Rectangle]::new(0,0,$bitmap.Width,$bitmap.Height));$bitmap.Save($RenderPath,[Drawing.Imaging.ImageFormat]::Png)}finally{$bitmap.Dispose();$sender.Form.Close()}
        } else { [void]$sender.Form.ShowDialog() }
    } finally { $sender.Form.Dispose() }
}
