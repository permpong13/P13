# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except,too-many-lines
"""Support P13.extension development and submit supporter-exclusive BIM tool ideas."""

__title__ = "Support\nP13"
__author__ = "Permpong Taweekul (P13)"
__doc__ = (
    "Support P13.extension development & maintenance:\n"
    "- Ko-fi (Card, Apple Pay, Google Pay - no signup required)\n"
    "- GitHub Sponsors\n"
    "- Scan QR (Ko-fi Worldwide & PromptPay Thailand/ASEAN)\n"
    "- Supporter Exclusive: Suggest new Revit tool ideas with slip verification\n\n"
    "Shift+Click: Open Ko-fi page directly in browser"
)

import json
import os

import clr
clr.AddReference("System")
clr.AddReference("System.Xml")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

import System
from System import Convert
from System.IO import FileStream, FileMode, FileAccess, FileShare, MemoryStream, StreamReader
from System.Net import HttpWebRequest, WebRequest, CredentialCache, SecurityProtocolType, ServicePointManager
from System.Text import Encoding
from System.Windows import Visibility, Clipboard, DataFormats
from System.Windows.Input import Key, ModifierKeys, Keyboard, Cursors
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Markup import XamlReader
from System.Windows.Media import ScaleTransform, PixelFormats
from System.Windows.Media.Imaging import (
    BitmapImage,
    BitmapCacheOption,
    TransformedBitmap,
    FormatConvertedBitmap,
    JpegBitmapEncoder,
    BitmapFrame,
)
from Microsoft.Win32 import OpenFileDialog

from pyrevit import script, forms, HOST_APP, EXEC_PARAMS

KOFI_URL = "https://ko-fi.com/permpong13"
GITHUB_SPONSORS_URL = "https://github.com/sponsors/permpong13"
GITHUB_REPO_URL = "https://github.com/permpong13/P13"

# Paste your Google Apps Script Web App URL (/exec) below:
IDEA_WEBHOOK_URL = "https://script.google.com/macros/s/AKfycbxGIDXMLlzJcCAl3xVCNFhza417DrVEGry1myQ1OnK0wqI08Mr2NcT2syOR1_hmDbffAw/exec"

IDEA_PROMPT_TEMPLATE = (
    "1. Current repetitive task / pain point:\n"
    "   - \n\n"
    "2. What the new button should automate:\n"
    "   - \n\n"
    "3. Expected output (e.g. Tag / Shared Parameter / Excel / View):\n"
    "   - "
)


def get_supporter_profile_path():
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    folder = os.path.join(appdata, "pyRevit")
    if not os.path.isdir(folder):
        folder = appdata
    return os.path.join(folder, "P13_Supporter_Profile.json")


def load_supporter_profile():
    path = get_supporter_profile_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as fp:
            raw = fp.read().decode("utf-8")
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_supporter_profile(credit_name, supporter_email):
    path = get_supporter_profile_path()
    try:
        payload = json.dumps(
            {"credit_name": credit_name or "", "supporter_email": supporter_email or ""},
            ensure_ascii=True,
        )
        with open(path, "wb") as fp:
            fp.write(payload.encode("utf-8"))
    except Exception:
        pass


def configure_tls_and_proxy():
    try:
        ServicePointManager.SecurityProtocol = (
            SecurityProtocolType.Tls12 | SecurityProtocolType.Tls11 | SecurityProtocolType.Tls
        )
    except Exception:
        pass
    try:
        if WebRequest.DefaultWebProxy is not None:
            WebRequest.DefaultWebProxy.Credentials = CredentialCache.DefaultCredentials
    except Exception:
        pass


def post_json_payload(url, payload_dict, timeout_ms=25000):
    """Send pure-ASCII escaped JSON via .NET HttpWebRequest (100% Thai-safe across IronPython & CPython)."""
    configure_tls_and_proxy()
    raw_json = json.dumps(payload_dict, ensure_ascii=True)
    body_bytes = Encoding.UTF8.GetBytes(raw_json)

    req = WebRequest.Create(url)
    if isinstance(req, HttpWebRequest):
        req.UserAgent = "P13-Revit-Support-Client/2.3"
        req.AllowAutoRedirect = True
    req.Method = "POST"
    req.ContentType = "application/json; charset=utf-8"
    req.Timeout = timeout_ms
    req.ContentLength = body_bytes.Length

    req_stream = req.GetRequestStream()
    try:
        req_stream.Write(body_bytes, 0, body_bytes.Length)
    finally:
        req_stream.Close()

    resp = req.GetResponse()
    reader = None
    try:
        reader = StreamReader(resp.GetResponseStream(), Encoding.UTF8)
        resp_text = reader.ReadToEnd()
        try:
            return True, json.loads(resp_text)
        except Exception:
            return True, {"ok": True, "raw": resp_text}
    finally:
        if reader is not None:
            reader.Close()
        resp.Close()


def encode_bitmap_source_to_jpeg(bmp_source, max_dim=900, quality=78):
    """Resize WPF BitmapSource to compact JPEG Base64 + frozen preview BitmapImage."""
    if bmp_source is None:
        return None, None, 0

    w = float(bmp_source.PixelWidth)
    h = float(bmp_source.PixelHeight)
    if w <= 0 or h <= 0:
        return None, None, 0

    scale = 1.0
    if w > max_dim or h > max_dim:
        scale = min(float(max_dim) / w, float(max_dim) / h)

    work_source = bmp_source
    if scale < 0.999:
        work_source = TransformedBitmap(bmp_source, ScaleTransform(scale, scale))

    try:
        if work_source.Format != PixelFormats.Bgr24:
            work_source = FormatConvertedBitmap(work_source, PixelFormats.Bgr24, None, 0.0)
    except Exception:
        pass

    mem = MemoryStream()
    try:
        encoder = JpegBitmapEncoder()
        encoder.QualityLevel = quality
        encoder.Frames.Add(BitmapFrame.Create(work_source))
        encoder.Save(mem)
        byte_arr = mem.ToArray()
        b64_str = Convert.ToBase64String(byte_arr)
        size_kb = max(1, int(round(len(byte_arr) / 1024.0)))

        mem.Position = 0
        preview_bmp = BitmapImage()
        preview_bmp.BeginInit()
        preview_bmp.CacheOption = BitmapCacheOption.OnLoad
        preview_bmp.StreamSource = mem
        preview_bmp.EndInit()
        preview_bmp.Freeze()
        return b64_str, preview_bmp, size_kb
    finally:
        mem.Close()
        mem.Dispose()


def set_revit_owner(wpf_win):
    try:
        hwnd = HOST_APP.uiapp.MainWindowHandle
        if hwnd != System.IntPtr.Zero:
            WindowInteropHelper(wpf_win).Owner = hwnd
    except Exception:
        pass


def load_unlocked_bitmap(image_path):
    """Load image into memory and close stream immediately so Update never hits a file lock."""
    if not image_path or not os.path.isfile(image_path):
        return None
    stream = None
    try:
        stream = FileStream(image_path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)
        bmp = BitmapImage()
        bmp.BeginInit()
        bmp.CacheOption = BitmapCacheOption.OnLoad
        bmp.StreamSource = stream
        bmp.EndInit()
        bmp.Freeze()
        return bmp
    except Exception:
        return None
    finally:
        if stream is not None:
            stream.Close()
            stream.Dispose()


QR_ZOOM_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Scan QR Code" Width="480" Height="560"
        WindowStartupLocation="CenterOwner" ResizeMode="NoResize"
        Background="#FFFFFF" FontFamily="Segoe UI">
    <Grid Margin="22">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <TextBlock Name="lbl_qr_title" FontSize="17" FontWeight="SemiBold"
                   Foreground="#1F252D" HorizontalAlignment="Center" Margin="0,0,0,10"/>
        <Border Grid.Row="1" BorderBrush="#E2E5EC" BorderThickness="1" CornerRadius="10" Padding="14" Background="#FFFFFF">
            <Image Name="img_zoom" Stretch="Uniform"/>
        </Border>
        <Button Name="btn_close_zoom" Grid.Row="2" Content="Close" Height="32" Width="110"
                Margin="0,14,0,0" HorizontalAlignment="Center" IsCancel="True"
                Background="#F0F2F5" BorderBrush="#C8CCD4" BorderThickness="1"/>
    </Grid>
</Window>
"""


IDEA_LAB_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Supporter Idea Box - P13.extension"
        Width="690" Height="705" MinWidth="650" MinHeight="650"
        WindowStartupLocation="CenterOwner"
        Background="#F4F5F7" FontFamily="Segoe UI" FontSize="12"
        AllowDrop="True"
        UseLayoutRounding="True" SnapsToDevicePixels="True">
    <Grid Margin="18">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <!-- Header & Honor Credit Banner -->
        <StackPanel Grid.Row="0" Margin="0,0,0,10">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="Auto"/>
                    <ColumnDefinition Width="*"/>
                </Grid.ColumnDefinitions>
                <Border Grid.Column="0" Background="#FFF4CE" BorderBrush="#F2C94C" BorderThickness="1"
                        CornerRadius="4" Padding="7,2" Margin="0,0,8,0" VerticalAlignment="Center">
                    <TextBlock Text="SUPPORTER EXCLUSIVE" Foreground="#8A5300" FontSize="10" FontWeight="Bold"/>
                </Border>
                <TextBlock Grid.Column="1" Text="Request a Custom BIM Tool or Feature"
                           FontSize="16" FontWeight="SemiBold" Foreground="#1F252D"
                           VerticalAlignment="Center" TextWrapping="Wrap"/>
            </Grid>
            <Border Background="#ECFDF5" BorderBrush="#A7F3D0" BorderThickness="1" CornerRadius="6" Padding="10,6" Margin="0,8,0,0">
                <TextBlock Foreground="#065F46" FontSize="11.5" TextWrapping="Wrap"
                           Text="VIP Supporter Credit: If your idea is built into P13.extension, we will credit 'Suggested by [Your Name]' in the official button tooltip!"/>
            </Border>
        </StackPanel>

        <!-- Discipline (Mapped cleanly to Summary Dashboard Tags) -->
        <Grid Grid.Row="1" Margin="0,0,0,8">
            <Grid.ColumnDefinitions>
                <ColumnDefinition Width="125"/>
                <ColumnDefinition Width="*"/>
            </Grid.ColumnDefinitions>
            <TextBlock Text="Discipline:" VerticalAlignment="Center" Foreground="#2C323D"/>
            <ComboBox Name="cmb_cat" Grid.Column="1" Height="26" SelectedIndex="0" VerticalContentAlignment="Center">
                <ComboBoxItem Tag="Architecture" Content="Architecture (Walls, Doors, Windows, Rooms)"/>
                <ComboBoxItem Tag="Structure" Content="Structure (Piles, Columns, Framing, Rebar)"/>
                <ComboBoxItem Tag="MEP" Content="MEP (Pipes, Ducts, Sleeves, Electrical)"/>
                <ComboBoxItem Tag="BIM Management" Content="BIM Management (Sheets, Views, QA/QC, Standards)"/>
                <ComboBoxItem Tag="General / Other" Content="General / Other (Schedules, Excel, Coordinates)"/>
            </ComboBox>
        </Grid>

        <Grid Grid.Row="2" Margin="0,0,0,8">
            <Grid.ColumnDefinitions>
                <ColumnDefinition Width="125"/>
                <ColumnDefinition Width="*"/>
            </Grid.ColumnDefinitions>
            <TextBlock Text="Tool Idea Title:" VerticalAlignment="Center" Foreground="#2C323D" FontWeight="SemiBold"/>
            <TextBox Name="txt_idea_title" Grid.Column="1" Height="26" VerticalContentAlignment="Center" Padding="6,0"/>
        </Grid>

        <!-- Credit Name & Email Row (Auto-remembered locally) -->
        <Grid Grid.Row="3" Margin="0,0,0,8">
            <Grid.ColumnDefinitions>
                <ColumnDefinition Width="125"/>
                <ColumnDefinition Width="*"/>
                <ColumnDefinition Width="95"/>
                <ColumnDefinition Width="*"/>
            </Grid.ColumnDefinitions>
            <TextBlock Text="Credit Name:" VerticalAlignment="Center" Foreground="#2C323D"
                       ToolTip="Name or alias to show in 'Suggested by ...'"/>
            <TextBox Name="txt_credit_name" Grid.Column="1" Height="26" VerticalContentAlignment="Center" Padding="6,0" Margin="0,0,10,0"
                     ToolTip="Your name or nickname for the button tooltip credit (saved locally for next time)"/>
            <TextBlock Grid.Column="2" Text="Your Email:" VerticalAlignment="Center" Foreground="#2C323D"/>
            <TextBox Name="txt_supporter_email" Grid.Column="3" Height="26" VerticalContentAlignment="Center" Padding="6,0"
                     ToolTip="Receive an automatic #P13-IDEA Ticket confirmation email"/>
        </Grid>

        <!-- Guided Prompt Description -->
        <Grid Grid.Row="4" Margin="0,0,0,10">
            <Grid.RowDefinitions>
                <RowDefinition Height="Auto"/>
                <RowDefinition Height="*"/>
            </Grid.RowDefinitions>
            <Grid Grid.Row="0" Margin="0,0,0,4">
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <TextBlock Text="Workflow Details (Guided Template):" Foreground="#2C323D" VerticalAlignment="Center" FontWeight="SemiBold"/>
                <Button Name="btn_reset_tpl" Grid.Column="1" Content="Reset Template" Height="22" Padding="8,0"
                        FontSize="11" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="1"/>
            </Grid>
            <TextBox Name="txt_idea_desc" Grid.Row="1" AcceptsReturn="True" TextWrapping="Wrap"
                     VerticalScrollBarVisibility="Auto" Padding="8" FontFamily="Segoe UI"/>
        </Grid>

        <!-- Supporter Verification + Drag & Drop Slip Attachment Card -->
        <Border Name="bdr_slip_dropzone" Grid.Row="5" Background="#FFFFFF" BorderBrush="#D0D7DE"
                BorderThickness="1" CornerRadius="6" Padding="12,10" AllowDrop="True">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="114"/>
                </Grid.ColumnDefinitions>
                <StackPanel Grid.Column="0" Margin="0,0,12,0">
                    <TextBlock Text="Supporter Verification (Required for Option 2 Direct Submit)"
                               FontWeight="SemiBold" Foreground="#1F252D" Margin="0,0,0,6"/>

                    <Grid Margin="0,0,0,3">
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="95"/>
                            <ColumnDefinition Width="180"/>
                            <ColumnDefinition Width="74"/>
                            <ColumnDefinition Width="*"/>
                        </Grid.ColumnDefinitions>
                        <TextBlock Text="Channel:" VerticalAlignment="Center" Foreground="#57606A"/>
                        <ComboBox Name="cmb_channel" Grid.Column="1" Height="25" SelectedIndex="0" VerticalContentAlignment="Center">
                            <ComboBoxItem Tag="PromptPay" Content="PromptPay / ASEAN QR"/>
                            <ComboBoxItem Tag="Ko-fi" Content="Ko-fi (Card / Apple / Google Pay)"/>
                            <ComboBoxItem Tag="Bank Transfer" Content="Bank Transfer"/>
                            <ComboBoxItem Tag="GitHub Sponsors" Content="GitHub Sponsors"/>
                            <ComboBoxItem Tag="Other" Content="Other"/>
                        </ComboBox>
                        <TextBlock Grid.Column="2" Text="  Time/Amt:" VerticalAlignment="Center" Foreground="#57606A"/>
                        <TextBox Name="txt_support_ref" Grid.Column="3" Height="25" VerticalContentAlignment="Center" Padding="6,0"
                                 ToolTip="Example: 14:35 - 100 THB"/>
                    </Grid>
                    <TextBlock Text="Example for Time/Amt: 14:35 - 100 THB (or Ko-fi receipt time)"
                               Foreground="#8C959F" FontSize="10.5" Margin="0,0,0,6"/>

                    <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
                        <Button Name="btn_browse_slip" Content="Attach Slip Image..." Height="26" Padding="10,0"
                                Background="#F6F8FA" BorderBrush="#D0D7DE" BorderThickness="1" Margin="0,0,6,0"/>
                        <Button Name="btn_paste_slip" Content="Paste Screenshot (Ctrl+V)" Height="26" Padding="10,0"
                                Background="#EFF6FF" BorderBrush="#BFDBFE" Foreground="#1D4ED8" BorderThickness="1" Margin="0,0,6,0"/>
                        <Button Name="btn_clear_slip" Content="Clear" Height="26" Padding="8,0"
                                Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="1" Visibility="Collapsed"/>
                    </StackPanel>
                    <TextBlock Name="lbl_slip_status"
                               Text="No slip attached yet (Browse, Drag &amp; Drop file here, or press Ctrl+V)"
                               Foreground="#6E7781" FontSize="11" Margin="0,5,0,0" TextWrapping="Wrap"/>
                </StackPanel>

                <!-- Thumbnail Preview Box -->
                <Border Grid.Column="1" Height="102" Background="#F8FAFC" BorderBrush="#CBD5E1" BorderThickness="1" CornerRadius="4" Padding="3">
                    <Grid>
                        <TextBlock Name="lbl_preview_hint" Text="Drop Slip&#x0a;Here" Foreground="#94A3B8" FontSize="11"
                                   TextAlignment="Center" HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        <Image Name="img_slip_preview" Stretch="Uniform" HorizontalAlignment="Center" VerticalAlignment="Center"/>
                    </Grid>
                </Border>
            </Grid>
        </Border>

        <!-- Action Buttons -->
        <Grid Grid.Row="6" Margin="0,12,0,0">
            <Grid.ColumnDefinitions>
                <ColumnDefinition Width="Auto"/>
                <ColumnDefinition Width="*"/>
                <ColumnDefinition Width="Auto"/>
            </Grid.ColumnDefinitions>
            <Button Name="btn_idea_kofi" Grid.Column="0" Content="Option 1: Copy Idea &amp; Pay on Ko-fi" Height="32" Padding="12,0"
                    Background="#FFFFFF" BorderBrush="#0078D4" BorderThickness="1" Foreground="#0078D4" FontWeight="SemiBold"
                    ToolTip="Copies your formatted idea and opens Ko-fi checkout so you can paste it into your support message"/>
            <StackPanel Grid.Column="2" Orientation="Horizontal">
                <Button Name="btn_send_direct" Content="Option 2: Send Direct to P13" Height="32" Padding="16,0" Margin="0,0,8,0"
                        Background="#1A7F37" Foreground="#FFFFFF" BorderThickness="0" FontWeight="SemiBold"
                        ToolTip="Submits your idea and slip directly to P13 and issues a VIP Ticket ID"/>
                <Button Name="btn_idea_close" Content="Cancel" Height="32" Width="76" IsCancel="True"
                        Background="#E4E6EB" Foreground="#1F252D" BorderThickness="0"/>
            </StackPanel>
        </Grid>
    </Grid>
</Window>
"""


SUPPORT_WINDOW_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Support P13.extension"
        Width="860" Height="720" MinWidth="820" MinHeight="660"
        WindowStartupLocation="CenterScreen"
        Background="#F3F4F6" FontFamily="Segoe UI" FontSize="12"
        UseLayoutRounding="True" SnapsToDevicePixels="True">
    <Window.Resources>
        <Style x:Key="ActionBtn" TargetType="Button">
            <Setter Property="Height" Value="32"/>
            <Setter Property="Padding" Value="14,0"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="Button">
                        <Border x:Name="bdr" Background="{TemplateBinding Background}"
                                BorderBrush="{TemplateBinding BorderBrush}"
                                BorderThickness="{TemplateBinding BorderThickness}"
                                CornerRadius="6" Padding="{TemplateBinding Padding}">
                            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="bdr" Property="Opacity" Value="0.88"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
    </Window.Resources>

    <Grid>
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <!-- 1. Revit 2026 Dark Slate Header -->
        <Border Grid.Row="0" Background="#1F252D" Padding="22,15">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="Auto"/>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <Border Width="42" Height="42" CornerRadius="8" Background="#0696D7" Margin="0,0,14,0" VerticalAlignment="Center">
                    <TextBlock Text="P13" Foreground="#FFFFFF" FontSize="16" FontWeight="Bold"
                               HorizontalAlignment="Center" VerticalAlignment="Center"/>
                </Border>
                <StackPanel Grid.Column="1" VerticalAlignment="Center" Margin="0,0,14,0">
                    <TextBlock Text="P13.extension &#x2014; BIM Automation Toolkit" FontSize="17" FontWeight="SemiBold" Foreground="#FFFFFF"/>
                    <TextBlock Text="Developed by Permpong Taweekul &#x2022; Keeping practical Revit tools free and updated for everyone."
                               Foreground="#B8C1CC" FontSize="11.5" Margin="0,3,0,0" TextWrapping="Wrap"/>
                </StackPanel>
                <Border Grid.Column="2" Background="#183D2C" BorderBrush="#2D7A53" BorderThickness="1"
                        CornerRadius="4" Padding="10,4" VerticalAlignment="Center">
                    <TextBlock Text="100% Free &amp; Open-Source" Foreground="#6EE7B7" FontSize="11" FontWeight="SemiBold"/>
                </Border>
            </Grid>
        </Border>

        <!-- 2. Main Content Body -->
        <Grid Grid.Row="1" Margin="20,14,20,12">
            <Grid.RowDefinitions>
                <RowDefinition Height="Auto"/>
                <RowDefinition Height="Auto"/>
                <RowDefinition Height="*"/>
            </Grid.RowDefinitions>

            <!-- Primary Instant Support Card -->
            <Border Grid.Row="0" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="1"
                    CornerRadius="8" Padding="16,13" Margin="0,0,0,10">
                <Grid>
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="Auto"/>
                    </Grid.ColumnDefinitions>
                    <StackPanel Grid.Column="0" VerticalAlignment="Center" Margin="0,0,16,0">
                        <Grid>
                            <Grid.ColumnDefinitions>
                                <ColumnDefinition Width="Auto"/>
                                <ColumnDefinition Width="*"/>
                            </Grid.ColumnDefinitions>
                            <Border Grid.Column="0" Background="#E6F4FF" CornerRadius="4" Padding="7,2" Margin="0,0,8,0" VerticalAlignment="Center">
                                <TextBlock Text="WORLDWIDE" Foreground="#0066B8" FontSize="10" FontWeight="Bold"/>
                            </Border>
                            <TextBlock Grid.Column="1" Text="Buy P13 a Coffee (Ko-fi / GitHub Sponsors)"
                                       FontSize="14.5" FontWeight="SemiBold" Foreground="#1F252D"
                                       VerticalAlignment="Center" TextWrapping="Wrap"/>
                        </Grid>
                        <TextBlock Text="Pay with Credit/Debit Card, Apple Pay, or Google Pay. No Ko-fi account required."
                                   Foreground="#57606A" FontSize="11.5" Margin="0,5,0,0" TextWrapping="Wrap"/>
                    </StackPanel>
                    <StackPanel Grid.Column="1" Orientation="Horizontal" VerticalAlignment="Center">
                        <Button Name="btn_kofi" Style="{StaticResource ActionBtn}"
                                Content="Support on Ko-fi" FontWeight="SemiBold"
                                Background="#0078D4" BorderBrush="#006CBE" Foreground="#FFFFFF" Margin="0,0,6,0"/>
                        <Button Name="btn_copy_kofi" Style="{StaticResource ActionBtn}"
                                Content="Copy Link" Background="#F6F8FA" BorderBrush="#D0D7DE" Foreground="#24292F" Margin="0,0,8,0"/>
                        <Button Name="btn_sponsors" Style="{StaticResource ActionBtn}"
                                Content="GitHub Sponsors" Background="#24292F" BorderBrush="#24292F" Foreground="#FFFFFF"/>
                    </StackPanel>
                </Grid>
            </Border>

            <!-- Supporter-Exclusive Idea Callout Banner -->
            <Border Grid.Row="1" Background="#F2F7FF" BorderBrush="#CFE2FF" BorderThickness="1"
                    CornerRadius="8" Padding="14,9" Margin="0,0,0,10">
                <Grid>
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="Auto"/>
                    </Grid.ColumnDefinitions>
                    <Grid Grid.Column="0" VerticalAlignment="Center" Margin="0,0,16,0">
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                        </Grid.ColumnDefinitions>
                        <Border Grid.Column="0" Background="#FFF4CE" BorderBrush="#F2C94C" BorderThickness="1"
                                CornerRadius="4" Padding="6,1" Margin="0,0,8,0" VerticalAlignment="Center">
                            <TextBlock Text="SUPPORTER PERK" Foreground="#8A5300" FontSize="10" FontWeight="Bold"/>
                        </Border>
                        <TextBlock Grid.Column="1"
                                   Text="Supported P13? Request custom Revit tools &amp; get credited in the official button tooltip!"
                                   Foreground="#1E3A5F" FontSize="12" VerticalAlignment="Center" TextWrapping="Wrap"/>
                    </Grid>
                    <Button Name="btn_suggest_idea" Grid.Column="1" Style="{StaticResource ActionBtn}"
                            Content="Suggest a Tool Idea" Height="30" FontWeight="SemiBold"
                            Background="#1652F0" BorderBrush="#1652F0" Foreground="#FFFFFF"/>
                </Grid>
            </Border>

            <!-- Two Equal QR Cards -->
            <Grid Grid.Row="2">
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="14"/>
                    <ColumnDefinition Width="*"/>
                </Grid.ColumnDefinitions>

                <!-- Left Card: Ko-fi Mobile QR -->
                <Border Grid.Column="0" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="1" CornerRadius="8" Padding="14">
                    <Grid>
                        <Grid.RowDefinitions>
                            <RowDefinition Height="Auto"/>
                            <RowDefinition Height="*"/>
                            <RowDefinition Height="Auto"/>
                        </Grid.RowDefinitions>
                        <StackPanel HorizontalAlignment="Center" Margin="0,0,0,6">
                            <TextBlock Text="Scan via Phone (Global)" FontSize="14" FontWeight="SemiBold" Foreground="#1F252D" HorizontalAlignment="Center"/>
                            <TextBlock Text="Apple Pay &#x2022; Google Pay &#x2022; Card (Click QR to enlarge)" FontSize="11" Foreground="#6E7781" HorizontalAlignment="Center" Margin="0,2,0,0"/>
                        </StackPanel>
                        <Border Name="bdr_kofi_qr" Grid.Row="1" Cursor="Hand" Background="#FFFFFF" Padding="4" ToolTip="Click to zoom QR code">
                            <Image Name="img_kofi_qr" Stretch="Uniform" HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        </Border>
                        <TextBlock Name="lbl_kofi_missing" Grid.Row="1" Text="Place qr_kofi.png in button folder"
                                   Foreground="#8C959F" HorizontalAlignment="Center" VerticalAlignment="Center" Visibility="Collapsed"/>
                        <TextBlock Grid.Row="2" Text="ko-fi.com/permpong13" FontSize="11.5" FontWeight="SemiBold"
                                   Foreground="#0078D4" HorizontalAlignment="Center" Margin="0,6,0,0"/>
                    </Grid>
                </Border>

                <!-- Right Card: PromptPay QR -->
                <Border Grid.Column="2" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="1" CornerRadius="8" Padding="14">
                    <Grid>
                        <Grid.RowDefinitions>
                            <RowDefinition Height="Auto"/>
                            <RowDefinition Height="*"/>
                            <RowDefinition Height="Auto"/>
                        </Grid.RowDefinitions>
                        <StackPanel HorizontalAlignment="Center" Margin="0,0,0,6">
                            <TextBlock Text="PromptPay / ASEAN QR" FontSize="14" FontWeight="SemiBold" Foreground="#1F252D" HorizontalAlignment="Center"/>
                            <TextBlock Text="Thai Banking Apps &amp; Cross-Border QR (Click to enlarge)" FontSize="11" Foreground="#6E7781" HorizontalAlignment="Center" Margin="0,2,0,0"/>
                        </StackPanel>
                        <Border Name="bdr_pp_qr" Grid.Row="1" Cursor="Hand" Background="#FFFFFF" Padding="4" ToolTip="Click to zoom QR code">
                            <Image Name="img_pp_qr" Stretch="Uniform" HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        </Border>
                        <TextBlock Name="lbl_pp_missing" Grid.Row="1" Text="Place qr_promptpay.png in button folder"
                                   Foreground="#8C959F" HorizontalAlignment="Center" VerticalAlignment="Center" Visibility="Collapsed"/>
                        <TextBlock Grid.Row="2" Text="PERMPONG TAWEEKUL (Zero-Fee Direct Transfer)" FontSize="11.5" FontWeight="SemiBold"
                                   Foreground="#1F252D" HorizontalAlignment="Center" Margin="0,6,0,0"/>
                    </Grid>
                </Border>
            </Grid>
        </Grid>

        <!-- 3. Footer -->
        <Border Grid.Row="2" Background="#FFFFFF" BorderBrush="#D8DEE4" BorderThickness="0,1,0,0" Padding="20,12">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
                    <Button Name="btn_star_github" Style="{StaticResource ActionBtn}"
                            Content="Star on GitHub" Height="30"
                            Background="#FFFFFF" BorderBrush="#D0D7DE" Foreground="#1F252D" Margin="0,0,8,0"/>
                    <Button Name="btn_copy_repo" Style="{StaticResource ActionBtn}"
                            Content="Copy Repo Link" Height="30"
                            Background="#F5FAFF" BorderBrush="#94C6FF" Foreground="#0066B8" Margin="0,0,12,0"/>
                    <TextBlock Name="lbl_toast" Text="" Foreground="#1A7F37" FontSize="11.5" VerticalAlignment="Center"/>
                </StackPanel>
                <Button Name="btn_close" Grid.Column="1" Style="{StaticResource ActionBtn}"
                        Content="Close" Height="30" Width="86" IsCancel="True"
                        Background="#EAECEF" BorderBrush="#D0D7DE" Foreground="#1F252D"/>
            </Grid>
        </Border>
    </Grid>
</Window>
"""


class SupportP13Controller(object):
    def __init__(self, bundle_dir):
        self.win = XamlReader.Parse(SUPPORT_WINDOW_XAML)
        set_revit_owner(self.win)

        self.kofi_bmp = load_unlocked_bitmap(os.path.join(bundle_dir, "qr_kofi.png"))
        self.pp_bmp = load_unlocked_bitmap(os.path.join(bundle_dir, "qr_promptpay.png"))

        img_kofi = self.win.FindName("img_kofi_qr")
        if self.kofi_bmp is not None:
            img_kofi.Source = self.kofi_bmp
            self.win.FindName("bdr_kofi_qr").MouseLeftButtonUp += lambda s, a: self._zoom_qr(
                "Ko-fi Mobile QR (ko-fi.com/permpong13)", self.kofi_bmp
            )
        else:
            self.win.FindName("lbl_kofi_missing").Visibility = Visibility.Visible

        img_pp = self.win.FindName("img_pp_qr")
        if self.pp_bmp is not None:
            img_pp.Source = self.pp_bmp
            self.win.FindName("bdr_pp_qr").MouseLeftButtonUp += lambda s, a: self._zoom_qr(
                "PromptPay QR - PERMPONG TAWEEKUL", self.pp_bmp
            )
        else:
            self.win.FindName("lbl_pp_missing").Visibility = Visibility.Visible

        self.lbl_toast = self.win.FindName("lbl_toast")
        self.win.FindName("btn_kofi").Click += lambda s, a: script.open_url(KOFI_URL)
        self.win.FindName("btn_copy_kofi").Click += self._copy_kofi_link
        self.win.FindName("btn_sponsors").Click += lambda s, a: script.open_url(GITHUB_SPONSORS_URL)
        self.win.FindName("btn_suggest_idea").Click += self._open_idea_dialog
        self.win.FindName("btn_star_github").Click += lambda s, a: script.open_url(GITHUB_REPO_URL)
        self.win.FindName("btn_copy_repo").Click += self._copy_repo_link
        self.win.FindName("btn_close").Click += lambda s, a: self.win.Close()

    def _copy_kofi_link(self, sender, args):
        try:
            Clipboard.SetText(KOFI_URL)
            self.lbl_toast.Text = "Copied ko-fi.com/permpong13!"
        except Exception:
            pass

    def _copy_repo_link(self, sender, args):
        try:
            Clipboard.SetText(GITHUB_REPO_URL)
            self.lbl_toast.Text = "Copied github.com/permpong13/P13!"
        except Exception:
            pass

    def _zoom_qr(self, title_text, bmp):
        zwin = XamlReader.Parse(QR_ZOOM_XAML)
        zwin.Owner = self.win
        zwin.FindName("lbl_qr_title").Text = title_text
        zwin.FindName("img_zoom").Source = bmp
        zwin.FindName("btn_close_zoom").Click += lambda s, a: zwin.Close()
        zwin.ShowDialog()

    def _open_idea_dialog(self, sender, args):
        iwin = XamlReader.Parse(IDEA_LAB_XAML)
        iwin.Owner = self.win

        cmb_cat = iwin.FindName("cmb_cat")
        txt_title = iwin.FindName("txt_idea_title")
        txt_credit = iwin.FindName("txt_credit_name")
        txt_email = iwin.FindName("txt_supporter_email")
        txt_desc = iwin.FindName("txt_idea_desc")
        cmb_channel = iwin.FindName("cmb_channel")
        txt_ref = iwin.FindName("txt_support_ref")

        lbl_slip_status = iwin.FindName("lbl_slip_status")
        lbl_preview_hint = iwin.FindName("lbl_preview_hint")
        img_slip_preview = iwin.FindName("img_slip_preview")
        btn_clear_slip = iwin.FindName("btn_clear_slip")
        btn_send = iwin.FindName("btn_send_direct")

        saved_prof = load_supporter_profile()
        txt_credit.Text = saved_prof.get("credit_name", "")
        txt_email.Text = saved_prof.get("supporter_email", "")
        txt_desc.Text = IDEA_PROMPT_TEMPLATE
        slip_state = {"b64": "", "filename": ""}

        def _apply_slip_bitmap(bmp_src, source_label):
            b64, prev_bmp, kb = encode_bitmap_source_to_jpeg(bmp_src)
            if not b64:
                forms.alert("Could not read the selected image.", title="Slip Image")
                return
            slip_state["b64"] = b64
            slip_state["filename"] = source_label
            img_slip_preview.Source = prev_bmp
            lbl_preview_hint.Visibility = Visibility.Collapsed
            btn_clear_slip.Visibility = Visibility.Visible
            lbl_slip_status.Text = "Attached: {0} ({1} KB compressed)".format(source_label, kb)

        def _on_browse_slip(s, a):
            dlg = OpenFileDialog()
            dlg.Title = "Select Transfer Slip or Payment Receipt Image"
            dlg.Filter = "Image Files (*.png;*.jpg;*.jpeg;*.bmp)|*.png;*.jpg;*.jpeg;*.bmp"
            if dlg.ShowDialog() == True:
                bmp = load_unlocked_bitmap(dlg.FileName)
                _apply_slip_bitmap(bmp, os.path.basename(dlg.FileName))

        def _on_paste_slip(s, a):
            try:
                if Clipboard.ContainsImage():
                    bmp_src = Clipboard.GetImage()
                    _apply_slip_bitmap(bmp_src, "clipboard_slip.jpg")
                else:
                    forms.alert(
                        "No image found in clipboard.\n\n"
                        "Tip: Press Win + Shift + S to capture your payment receipt, then press Ctrl + V.",
                        title="Paste Screenshot"
                    )
            except Exception as ex:
                forms.alert("Clipboard paste error:\n{0}".format(ex), title="Paste Error")

        def _on_drop_slip(s, a):
            try:
                if a.Data.GetDataPresent(DataFormats.FileDrop):
                    files = a.Data.GetData(DataFormats.FileDrop)
                    if files and len(files) > 0:
                        fpath = str(files[0])
                        ext = os.path.splitext(fpath)[1].lower()
                        if ext in (".png", ".jpg", ".jpeg", ".bmp"):
                            bmp = load_unlocked_bitmap(fpath)
                            _apply_slip_bitmap(bmp, os.path.basename(fpath))
                            a.Handled = True
                        else:
                            forms.alert("Please drop an image file (.png, .jpg, .bmp).", title="Slip Image")
            except Exception:
                pass

        def _on_clear_slip(s, a):
            slip_state["b64"] = ""
            slip_state["filename"] = ""
            img_slip_preview.Source = None
            lbl_preview_hint.Visibility = Visibility.Visible
            btn_clear_slip.Visibility = Visibility.Collapsed
            lbl_slip_status.Text = "No slip attached yet (Browse, Drag & Drop file here, or press Ctrl+V)"

        def _on_window_keydown(s, a):
            if a.Key == Key.V and (Keyboard.Modifiers & ModifierKeys.Control) == ModifierKeys.Control:
                if Clipboard.ContainsImage():
                    _on_paste_slip(s, a)
                    a.Handled = True

        def _get_combo_tag(cmb_ctrl, fallback):
            item = cmb_ctrl.SelectedItem
            if item is None:
                return fallback
            tag_val = getattr(item, "Tag", None)
            if tag_val:
                return str(tag_val)
            return str(item.Content)

        def _collect_fields():
            cat = _get_combo_tag(cmb_cat, "General / Other")
            channel = _get_combo_tag(cmb_channel, "PromptPay")
            title = (txt_title.Text or "").strip()
            credit = (txt_credit.Text or "").strip()
            email = (txt_email.Text or "").strip()
            desc = (txt_desc.Text or "").strip()
            ref = (txt_ref.Text or "").strip()
            revit_ver = str(HOST_APP.version) if HOST_APP else "Revit"
            return {
                "client_tag": "P13-SUPPORTER-BOX",
                "category": cat,
                "support_channel": channel,
                "title": title,
                "credit_name": credit,
                "supporter_email": email,
                "description": desc,
                "support_ref": ref,
                "revit_version": revit_ver,
                "slip_base64": slip_state["b64"],
                "slip_filename": slip_state["filename"],
            }

        def _on_reset_tpl(s, a):
            txt_desc.Text = IDEA_PROMPT_TEMPLATE

        def _on_kofi_idea(s, a):
            data = _collect_fields()
            if not data["title"]:
                forms.alert("Please enter a short Tool Idea Title first.", title="Tool Idea")
                return
            save_supporter_profile(data["credit_name"], data["supporter_email"])
            formatted = (
                "[Category] {0}\n[Revit] {1}\n[Credit] {2}\n[Idea] {3}\n\n{4}"
            ).format(
                data["category"],
                data["revit_version"],
                data["credit_name"] or "Supporter",
                data["title"],
                data["description"] or "-",
            )
            try:
                Clipboard.SetText(formatted)
            except Exception:
                pass
            script.open_url(KOFI_URL)
            iwin.Close()
            self.lbl_toast.Text = "Idea copied! Paste (Ctrl+V) in your Ko-fi support message."

        def _on_send_direct(s, a):
            data = _collect_fields()
            if not data["title"] or not data["description"] or data["description"] == IDEA_PROMPT_TEMPLATE.strip():
                forms.alert(
                    "Please fill in the Tool Idea Title and your Workflow Details.",
                    title="Missing Idea Details"
                )
                return
            if not data["support_ref"]:
                forms.alert(
                    "Direct submission is reserved for P13 supporters.\n\n"
                    "Please enter your transfer time & amount (e.g. '14:35 - 100 THB').",
                    title="Supporter Verification Required"
                )
                return
            if not data["slip_base64"]:
                forms.alert(
                    "Please attach your transfer slip image (Browse, Drag & Drop, or Ctrl+V)\n"
                    "to verify your support, or use 'Option 1: Copy Idea & Pay on Ko-fi'.",
                    title="Transfer Slip Required"
                )
                return
            if "PASTE_YOUR_WEB_APP_ID_HERE" in IDEA_WEBHOOK_URL:
                forms.alert(
                    "IDEA_WEBHOOK_URL has not been configured in script.py yet.",
                    title="Setup Required"
                )
                return

            btn_send.IsEnabled = False
            btn_send.Content = "Uploading..."
            iwin.Cursor = Cursors.Wait
            try:
                ok, resp_data = post_json_payload(IDEA_WEBHOOK_URL, data)
                if ok and isinstance(resp_data, dict) and resp_data.get("ok") is not False:
                    save_supporter_profile(data["credit_name"], data["supporter_email"])
                    ticket = resp_data.get("ticket_id", "#P13-VIP")
                    iwin.Close()
                    self.lbl_toast.Text = "Submitted! VIP Ticket {0}".format(ticket)
                    forms.alert(
                        "Thank you so much for supporting P13.extension!\n\n"
                        "Your VIP Ticket ID: {0}\n"
                        "Your idea and transfer slip have been sent directly to Permpong (P13).".format(ticket),
                        title="VIP Idea Submitted"
                    )
                else:
                    err_msg = resp_data.get("error", "Unknown server error") if isinstance(resp_data, dict) else "Failed"
                    forms.alert("Server returned error:\n{0}".format(err_msg), title="Submit Error")
            except Exception as ex:
                forms.alert("Could not reach server:\n{0}".format(ex), title="Connection Error")
            finally:
                iwin.Cursor = Cursors.Arrow
                btn_send.IsEnabled = True
                btn_send.Content = "Option 2: Send Direct to P13"

        iwin.PreviewKeyDown += _on_window_keydown
        iwin.Drop += _on_drop_slip
        iwin.FindName("btn_reset_tpl").Click += _on_reset_tpl
        iwin.FindName("btn_browse_slip").Click += _on_browse_slip
        iwin.FindName("btn_paste_slip").Click += _on_paste_slip
        btn_clear_slip.Click += _on_clear_slip
        iwin.FindName("btn_idea_kofi").Click += _on_kofi_idea
        btn_send.Click += _on_send_direct
        iwin.FindName("btn_idea_close").Click += lambda s, a: iwin.Close()
        iwin.ShowDialog()

    def show(self):
        self.win.ShowDialog()


def main():
    is_shift = bool(getattr(EXEC_PARAMS, "config_mode", False)) or bool(globals().get("__shiftclick__", False))
    if is_shift:
        script.open_url(KOFI_URL)
        return

    bundle_dir = os.path.dirname(os.path.abspath(__file__))
    SupportP13Controller(bundle_dir).show()


if __name__ == "__main__":
    main()
else:
    main()
