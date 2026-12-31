# Patrik's WiFi Share

**English** | [Slovensky](README_sk.md)

Share folders between computers and your phone on the same Wi-Fi. No cloud, no account and no cables: files go straight from one device to the other.

https://github.com/user-attachments/assets/056aabb9-4d3d-4896-a031-fe338e886f00

Music: [Proximity](https://pixabay.com/music/drum-n-bass-proximity-liquid-drum-and-bass-186378/) by penguinmusic from Pixabay.

![Main window with a transfer in progress](docs/img/en/main-window.png)

**[Download the latest version for Windows and Android](../../releases/latest)**

## Features

- **Fast encrypted mode** between devices that have the app. An interrupted transfer continues where it stopped.
- **Finds devices by itself.** You pair them once, by comparing a six-digit code or scanning a QR code.
- **Drag and send.** Drop files on a device in the window, or send them from File Explorer with **Send to**.
- **Texts and links** can be sent straight to the other device.
- **Photo previews and search** in the other device's folders.
- **Phone photos back themselves up** to the computer when you are home on Wi-Fi.
- **Folder sync** between two computers, keeping older versions of changed files.
- **Total Commander plugin:** open a device like a drive.
- **Several devices at once**, in both directions. Progress and speed are shown in the corner of the window.
- **Separate rules for each network.** On a new network the app asks first and shares nothing until you answer.
- **Permissions for each folder:** read only, read and upload new files, or everything.
- **Encrypted FTP** (FTPS) for devices without the app.
- **English, Slovak and Czech**, chosen separately on each device.
- **3D view** of your setup with animated cables and transfers, on Windows and on the phone.
- Six colour themes, animated backgrounds and sounds. The look can be matched across all paired devices.

## Installing on Windows

1. Download `Patriks-WiFi-Share-…-setup.exe` from the [releases](../../releases/latest) page and run it. It installs for your account only, without administrator rights, and adds the app to the Start menu.
2. Newer versions are installed the same way over the old one. Your settings and paired devices are kept.

Without installing: download `Patriks-WiFi-Share-…-windows.zip`, unpack it somewhere permanent and start **Patriks WiFi Share.exe**. Keep the `_internal` folder next to it.

The program is not signed, so Windows may show a blue warning. Continue with **More info** and **Run anyway**. You don't need to install Python or anything else. Tested on Windows 11 (64-bit).

When Windows asks about the **firewall**, allow access, otherwise other devices can't connect. You can also do this later in **Settings**, under **Firewall access**.

## How to use it

### 1. Add folders

Click **Add folder** and choose what others may do with each one. **Read and upload new** suits phones: nothing can be deleted or overwritten.

### 2. Pair your devices

Open the app on both devices on the same Wi-Fi. Under **Found on the network**, click **Pair** and compare the code.

![Comparing the code while pairing](docs/img/en/pairing.png)

Confirm it only if it is **the same** on both screens. This is what guarantees that nobody has got in between you.

With a phone you can skip the comparison: click **Show QR code** on the computer and choose **Scan QR code** on the phone. The code is valid for two minutes and works once.

![QR code for pairing](docs/img/en/qr-code.png)

### 3. Transfer files

Click a paired device, open a folder and select files. If the folder allows it, you can also send files to it. You can send files by dragging them from File Explorer onto the device too, in both the 2D and the 3D view.

In File Explorer you can also right-click and choose **Send to**, **Patrik's WiFi Share**. On Windows 11 this menu is under **Show more options**.

| Choosing files | Transfers in the corner of the window |
|---|---|
| ![Choosing photos with previews](docs/img/en/previews.png) | ![Three transfers at once](docs/img/en/transfers.png) |

### Texts and links

Click **Send text** on a paired device. A card appears on the other side, where the text can be copied or the link opened. Nothing is sent, copied or opened by itself, and received text is not saved anywhere.

![Received text with a link](docs/img/en/received-text.png)

### Automatic photo backup from the phone

1. On the computer, add a folder for photos and set it to **Read and upload new**.
2. On the phone, open **Settings** and turn on **Back up photos**.
3. Choose the computer, folder and albums, and allow access to your photos.

New photos, and videos if you want, are then copied by themselves whenever the phone is on the same Wi-Fi as the computer and sharing is on. Never over mobile data. On the computer they are sorted by month. Nothing is deleted or overwritten, on the phone or on the computer. If you delete a photo on the phone, the copy on the computer stays. If the connection drops, the backup continues by itself from where it stopped.

<p align="center"><img src="docs/img/en/android-backup.png" width="30%" alt="Photo backup settings on the phone"></p>

### Syncing between computers

Click **Sync** in the top left, then **New sync**, and choose the computer and a folder on each side. The folder on the other computer must be set to **Read, upload and delete**. You only set this up on one of the two computers.

Nothing is deleted on the first connection. After that, every change and deletion is carried over to the other computer. If a file changed on both, both versions are kept. Deleted and overwritten files stay among the older versions for 30 days, up to 5 GB. If many files were about to be deleted or overwritten at once, the app asks first.

![Confirming a larger change while syncing](docs/img/en/sync.png)

Sync does not replace a backup: what you delete on one computer is deleted on the other too.

### Total Commander

Download `Patriks-WiFi-Share-…-total-commander.zip` from the [releases](../../releases/latest) page and open it in Total Commander, which will offer to install it. The app must be running.

You will find your devices in Total Commander's **Network** under **Patrik's WiFi Share**. Each one contains the folders it shares, and the usual keys such as F5 for copying work there, as do photo previews.

![A phone and a computer in Total Commander](docs/img/en/total-commander.png)

To have a device at the top like a drive, select it, press **Alt+Enter**, then right-click an empty spot in the top button bar and choose **Paste**.

### 3D view

Switch **2D** to **3D** at the top of the window. Drag with the mouse to rotate the scene, use the wheel to zoom and double-click to reset it. Folders, devices and the connector can be clicked just as in 2D. On the phone, rotate with one finger, zoom with two and double-tap to reset.

![3D view with folders, the connector and devices](docs/img/en/view-3d.png)

### A device without the app

Connect with **FileZilla**, **WinSCP** or another program that supports FTPS. The address, user name and password are at the bottom of the window. The program will ask about an unknown certificate the first time, because the app issues its own.

File Explorer in Windows does not support encrypted FTP. If you need it, turn on **Also allow unencrypted FTP** in the settings. The password and files then travel over the network in readable form.

## Settings

![Network and FTP settings](docs/img/en/settings.png)

| Setting | Default | What it does |
|---|---|---|
| Start with Windows | off | The app waits next to the clock after you sign in. |
| Language | English | English, Slovenčina or Čeština. |
| Network discovery | on | Devices are found through mDNS. When off, you are not visible on the network and addresses are entered by hand. |
| Send to in File Explorer | on | Adds the app to the **Send to** menu. |
| New version notice | on | Asks GitHub for the latest version number once a day. Downloads and installs nothing. |
| FTP access | on | For devices without the app, always encrypted. |
| Also allow unencrypted FTP | off | For File Explorer and older programs. |

### Uninstalling

1. In **Settings**, turn off **Start with Windows** and **Send to in File Explorer**.
2. If you used the installer, remove the app in **Windows Settings → Apps → Installed apps**. With the zip, quit the app from its icon next to the clock and delete its folder.
3. To remove your settings and paired devices too, delete `%APPDATA%\WiFiShare`.
4. If you allowed firewall access, remove the rules in **Windows Defender Firewall → Allow an app**. The rule added from the app is removed with this command, run as administrator: `netsh advfirewall firewall delete rule name="WiFi Share (FTP)"`
5. The Total Commander plugin is removed in **Configuration → Options → Plugins → File system plugins**.

## Android phone

<p>
  <img src="docs/img/en/android-main.png" width="24%" alt="Main screen with two transfers">
  <img src="docs/img/en/android-code.png" width="24%" alt="Comparing the code">
  <img src="docs/img/en/android-files.png" width="24%" alt="Choosing files on the computer">
  <img src="docs/img/en/android-lagoon.png" width="24%" alt="The Lagoon theme">
</p>

It works the same way as on Windows. You can also send files, texts and links to the computer from another app with **Share**. Received files are saved in **Download / WiFi Share**.

### Installing

1. On a phone with Android 10 or newer, open the [releases](../../releases/latest) page and download `Patriks-WiFi-Share-…-android.apk`.
2. Open it. If the phone asks, allow the browser to install apps. The app is not from the Play Store, so the phone may show a warning.
3. Install newer versions the same way over the old one. Your settings and paired devices are kept.

## Security

- Fast mode uses TLS 1.3, and both sides prove who they are with a key exchanged during pairing. A device that is not paired can't get to your files.
- The app shares only on networks you allow, and only with devices on the same network.
- Files and texts don't go over the internet. The only outside connection is asking GitHub about a new version, which can be turned off.
- The phone uses the camera only while the QR code scanner is open. The picture is not saved anywhere.
- It does not scan the network. It uses ordinary mDNS, just like printers and TVs.
- Anyone on the same Wi-Fi can see the device name and could overload the sharing, but can't get to your files.
- The program has not had an independent security audit.

The exact protocol is described in [PROTOCOL.md](PROTOCOL.md) (in Slovak).

## Privacy

The app has no account, no statistics and no server of ours. Files and texts go only between your own devices on the local network.

- With **Network discovery** on, your device name is visible to others on the same network.
- On Windows, **New version notice** (on by default) asks GitHub once a day for the latest version number. GitHub sees your IP address, as with any web request; the app sends no version and nothing about your computer. You can turn it off in **Settings**.

## Code signing policy

Releases are **not signed yet**. We plan to apply for free code signing for open source projects from [SignPath.io](https://about.signpath.io), with a certificate by [SignPath Foundation](https://signpath.org).

- Author, reviewer and release approver: [patrikporuban](https://github.com/patrikporuban)
- Windows files are built from this repository by [GitHub Actions](.github/workflows/release.yml).
- Privacy: see [Privacy](#privacy) above.

## For developers

You need Python 3.13 and Windows.

```
pip install -r wifishare/requirements.txt pyinstaller
python wifishare/app.py
```

Tests:

```
python tests/test_ui.py
python tests/test_page.py
python tests/test_ftps.py
python tests/test_fast.py
python tests/test_app14.py
python tests/test_app15.py
python tests/test_lang.py
python tests/test_sync.py
python tests/test_commander.py
```

Build the mobile app in the [`android`](android) folder with JDK 21 and the Android SDK:

```
cd android
gradlew assembleDebug
```

The Total Commander plugin is built by `totalcmd/build.ps1`, which needs Zig 0.17.1. It is tested by `tests/test_wfx.py`.

The standalone program is built by `build.ps1`, with the result in the `dist` folder. You can also view the window in a browser with made-up data: `wifishare/ui/index.html#ukazka`.

### New release

On GitHub, open **Actions**, **Nové vydanie** (New release), **Run workflow** and choose the kind of change. The version number is raised automatically from the last release, the tests run, and the new release gets the Windows zip, the Android APK and the Total Commander plugin.

| Change | Example |
|---|---|
| oprava (fix) | 1.0.0 → 1.0.1 |
| novinka (feature) | 1.0.1 → 1.1.0 |
| velka (major) | 1.1.0 → 2.0.0 |

The APK is signed with a key from the repository secrets `WFS_KEY_BASE64` and `WFS_KEY_PASSWORD`. If you copy the repository, create your own key with the alias `wifishare` and change its fingerprint in `release.yml`.

## License

[MIT](LICENSE)
