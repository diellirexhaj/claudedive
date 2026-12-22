# A harmless window to test ClaudeDive with. It writes what was saved to the
# file given as the first argument and closes by itself after a while.
param([string]$Result, [int]$Seconds = 120)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$form = New-Object System.Windows.Forms.Form -Property @{
    Text = 'ClaudeDive test form'; Width = 460; Height = 400; StartPosition = 'CenterScreen'; ShowInTaskbar = $true }
$script:row = 16
function Add-Control($type, $label, $properties) {
    if ($label) {
        $text = New-Object System.Windows.Forms.Label -Property @{ Text = $label; Left = 16; Top = $script:row + 3; Width = 110 }
        $form.Controls.Add($text)
    }
    $control = New-Object "System.Windows.Forms.$type" -Property $properties
    $control.Left = 130; $control.Top = $script:row; $control.Width = 280
    if ($label) { $control.AccessibleName = $label }
    $form.Controls.Add($control)
    $script:row += 40
    $control
}
$name = Add-Control TextBox 'Name' @{}
$secret = Add-Control TextBox 'Password' @{ UseSystemPasswordChar = $true }
$colour = Add-Control ComboBox 'Colour' @{ DropDownStyle = 'DropDownList' }
[void]$colour.Items.AddRange(@('Red', 'Green', 'Blue'))
$news = Add-Control CheckBox '' @{ Text = 'Newsletter' }
$list = Add-Control ListBox 'City' @{ Height = 60 }
[void]$list.Items.AddRange(@('Prizren', 'Vienna', 'Oslo'))
$script:row += 30
$save = Add-Control Button '' @{ Text = 'Save' }
$status = Add-Control Label '' @{ Text = 'Not saved' }
$save.Add_Click({
    $status.Text = 'Saved'
    @{ name = $name.Text; password = $secret.Text; colour = [string]$colour.SelectedItem
       newsletter = $news.Checked; city = [string]$list.SelectedItem } | ConvertTo-Json -Compress |
        Set-Content -LiteralPath $Result -Encoding UTF8
})
$timer = New-Object System.Windows.Forms.Timer -Property @{ Interval = $Seconds * 1000 }
$timer.Add_Tick({ $form.Close() })
$timer.Start()
[void]$form.ShowDialog()
