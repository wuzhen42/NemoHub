import sys
import os
import subprocess
import datetime
import tempfile
import threading
import shutil
import zipfile
import platform
import ctypes

import tzlocal
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QVBoxLayout,
    QSpacerItem,
    QSizePolicy,
    QApplication,
    QFileDialog,
)
from qfluentwidgets import (
    qconfig,
    ComboBoxSettingCard,
    SwitchSettingCard,
    HyperlinkCard,
    PushSettingCard,
    PrimaryPushSettingCard,
    MessageDialog,
    InfoBar,
    InfoBarPosition,
)
from qfluentwidgets import FluentIcon as FIF
import requests
from packaging import version

import app.utils as utils
from app.config import cfg, get_api_domain
from app.proxy import ProxySettingsCard

INNO_APP_ID = "{5842F03E-BE75-4F9A-AD5A-119EAB5A0B9E}"


def _normalize_windows_dir(path):
    return path.strip().replace("/", "\\").rstrip("\\").lower()


def _detect_installer_scope(install_dir=None, winreg_module=None):
    if winreg_module is None:
        if platform.system() != "Windows":
            return None
        import winreg as winreg_module

    current_dir = _normalize_windows_dir(
        install_dir or os.path.dirname(os.path.realpath(sys.executable))
    )
    subkey = (
        rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{INNO_APP_ID}_is1"
    )
    views = (
        winreg_module.KEY_READ | winreg_module.KEY_WOW64_32KEY,
        winreg_module.KEY_READ | winreg_module.KEY_WOW64_64KEY,
    )
    for scope, root in (
        ("currentuser", winreg_module.HKEY_CURRENT_USER),
        ("allusers", winreg_module.HKEY_LOCAL_MACHINE),
    ):
        for access in views:
            try:
                with winreg_module.OpenKey(root, subkey, 0, access) as key:
                    location, _ = winreg_module.QueryValueEx(key, "InstallLocation")
            except OSError:
                continue
            if location and _normalize_windows_dir(location) == current_dir:
                return scope
    return None


def _build_installer_args(scope):
    if scope == "currentuser":
        return "/SILENT /CURRENTUSER /CLOSEAPPLICATIONS /LAUNCH=1"
    if scope == "allusers":
        return "/SILENT /ALLUSERS /CLOSEAPPLICATIONS /LAUNCH=1"
    return "/CLOSEAPPLICATIONS"


def _launch_installer(installer_path, args, workdir):
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "open", installer_path, args, workdir, 1
    )
    if result <= 32:
        raise OSError(f"Failed to launch installer (ShellExecuteW code {result})")


class SettingsWidget(QFrame):
    def __init__(self, api, parent=None):
        super().__init__(parent=parent)
        self.api = api
        self.currentHub = version.Version("0.2.2")
        self.latestHub = None
        self.currentNemo = None
        self.stableNemo = None
        self.nightlyNemo = None
        self.expired = None

        self.setObjectName("Settings")
        self.setup()
        if cfg.checkUpdateAtStartUp.value:
            if platform.system() == "Windows":
                self.checkHubVersion()
            self.checkNemoVersion()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.onCheckUpdate)
        self.timer.start(1000)

    def onCheckUpdate(self):
        if self.latestHub and self.latestHub > self.currentHub:
            latest_hub = self.latestHub
            self.latestHub = None
            title = self.tr("New version of NemoHub detected")
            content = self.tr(
                "Current version of NemoHub is {current}. The latest version is {latest}, Do you want to update?"
            ).format(current=self.currentHub, latest=latest_hub)
            parent = self.parent().parent().parent()
            w = MessageDialog(title, content, parent)
            if w.exec():
                tmpdir = tempfile.mkdtemp()
                installer_path = os.path.join(tmpdir, "NemoHubInstaller.exe")
                try:
                    with requests.get(
                        f"https://{get_api_domain()}/api/nemohub/{latest_hub}/installer",
                        proxies=utils.get_proxies(),
                        stream=True,
                        timeout=(10, 60),
                    ) as recv:
                        recv.raise_for_status()
                        with open(installer_path, "wb") as f:
                            for chunk in recv.iter_content(chunk_size=65536):
                                if chunk:
                                    f.write(chunk)

                    args = _build_installer_args(_detect_installer_scope())
                    _launch_installer(installer_path, args, tmpdir)
                except Exception as exc:
                    shutil.rmtree(tmpdir, ignore_errors=True)
                    InfoBar.error(
                        title=self.tr("Update failed"),
                        content=str(exc),
                        orient=Qt.Horizontal,
                        isClosable=True,
                        position=InfoBarPosition.TOP,
                        duration=-1,
                        parent=parent or self,
                    )
                    return

                QApplication.quit()
                sys.exit(0)

        if not self.currentNemo:
            return

        hasUpdate = False
        if cfg.useNightlyVersion.value:
            if self.nightlyNemo and self.nightlyNemo[1] > self.currentNemo[1]:
                hasUpdate = True
        elif self.stableNemo:
            if self.currentNemo[0] == "nightly":
                hasUpdate = True
            elif self.stableNemo[0] > version.parse(self.currentNemo[0]):
                hasUpdate = True

        if hasUpdate:
            title = self.tr("New version of NemoMaya detected")
            if cfg.useNightlyVersion.value:
                currentDate = self.currentNemo[1].strftime("%Y-%m-%d")
                latestDate = self.nightlyNemo[1].strftime("%Y-%m-%d")
                if self.currentNemo[0] == "v0.0.0":
                    message = self.tr(
                        "NemoMaya seems not installed on your machine yet.\nThe latest nightly version is released at {date}."
                    ).format(date=latestDate)
                elif self.currentNemo[0] == "nightly":
                    message = self.tr(
                        "Current version of NemoMaya is released at {current}.\nThe latest nightly version is released at {latest}."
                    ).format(current=currentDate, latest=latestDate)
                else:
                    message = self.tr(
                        "Current version of NemoMaya is {version}.\nThe latest nightly version is released at {date}."
                    ).format(version=self.currentNemo[0], date=latestDate)
            else:
                if self.currentNemo[0] == "v0.0.0":
                    message = self.tr(
                        "NemoMaya seems not installed on your machine yet.\nThe latest stable version is {version}."
                    ).format(version=self.stableNemo[0])
                else:
                    message = self.tr(
                        "Current version of NemoMaya is {current}.\nThe latest stable version is {latest}."
                    ).format(current=self.currentNemo[0], latest=self.stableNemo[0])
            content = self.tr(
                "{message}\nDo you want to update now? It would take a while.\nNOTICE: all maya instances using Nemo should be closed before update."
            ).format(message=message)
            parent = self.parent().parent().parent()
            w = MessageDialog(title, content, parent)

            if w.exec():
                if not self._has_admin_privileges():
                    InfoBar.error(
                        title=self.tr("Administrator privileges required"),
                        content=self.tr(
                            "Please restart NemoHub as administrator."
                        ),
                        orient=Qt.Horizontal,
                        isClosable=True,
                        position=InfoBarPosition.TOP,
                        duration=-1,
                        parent=parent or self,
                    )
                    self.stableNemo = None
                    self.nightlyNemo = None
                    return

                target_version = (
                    "nightly"
                    if cfg.useNightlyVersion.value
                    else str(self.stableNemo[0])
                )
                recv = requests.get(
                    f"https://www.{get_api_domain()}/api/release/{target_version}/maya",
                    proxies=utils.get_proxies(),
                    stream=True,
                )
                tmpdir = tempfile.mkdtemp()
                output_path = f"{tmpdir}/NemoMaya_{target_version}.zip"
                with open(output_path, "wb") as f:
                    shutil.copyfileobj(recv.raw, f)
                with zipfile.ZipFile(output_path, allowZip64=True) as archive:
                    archive.extractall(tmpdir)
                os.remove(output_path)

                if platform.system() == "Windows":
                    path_modules = f"{os.path.expanduser('~')}/Documents/maya/modules"
                else:
                    path_modules = f"{os.path.expanduser('~')}/maya/modules"
                target_dir = f"{path_modules}/Nemo"
                if os.path.isdir(target_dir):
                    shutil.rmtree(target_dir)
                shutil.copytree(f"{tmpdir}/Nemo", target_dir)
                shutil.copy(f"{tmpdir}/nemo.mod", path_modules)
                InfoBar.success(
                    title=self.tr("NemoMaya updated"),
                    content=self.tr("You can restart maya to try latest features now"),
                    orient=Qt.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP,
                    duration=-1,
                    parent=parent or self,
                )
                self.currentNemo = None
                self.stableNemo = None
                self.nightlyNemo = None
                self.checkNemoVersion()
            else:
                self.currentNemo = None
        else:
            self.currentNemo = None

    def checkNemoVersion(self):
        def run(widget, card):
            if not cfg.mayaVersion.value:
                return
            try:
                result = utils.call_maya(
                    [
                        "import NemoMaya",
                        "print(NemoMaya.get_version())",
                        "print(NemoMaya.get_timestamp())",
                    ]
                )
                if not result:
                    return
            except subprocess.CalledProcessError:
                self.currentNemo = ("v0.0.0", datetime.date.min)
                return

            version, ts = result.splitlines()[-2:]
            ts = datetime.datetime.strptime(ts, "%Y%m%d%H%M")
            ts = datetime.datetime(
                ts.year,
                ts.month,
                ts.day,
                ts.hour,
                ts.minute,
                tzinfo=datetime.timezone.utc,
            )
            ts = ts.astimezone(tzlocal.get_localzone())
            widget.currentNemo = (version, ts.date())
            card.setContent(
                "Version: {version} Date:{date}".format(
                    version=version, date=ts.strftime("%Y-%m-%d %I:%M")
                )
            )

        threading.Thread(target=run, args=(self, self.nemoCard)).start()

        def run(widget):
            response = requests.get(
                f"https://{get_api_domain()}/api/releases", proxies=utils.get_proxies()
            ).json()
            versions = []
            widget.nightlyNemo = ("None", datetime.date.min)
            for item in response:
                date = datetime.datetime.strptime(item["date"], "%Y/%m/%d").date()
                ver = item["version"]
                if ver == "nightly":
                    widget.nightlyNemo = (ver, date)
                else:
                    versions.append((version.parse(ver), date))
            widget.stableNemo = max(versions, key=lambda item: item[1])

        threading.Thread(target=run, args=(self,)).start()

    def checkHubVersion(self):
        def run(widget):
            response = requests.get(
                f"https://{get_api_domain()}/api/latest/nemohub",
                proxies=utils.get_proxies(),
            ).json()
            widget.latestHub = version.parse(response["version"])

        threading.Thread(target=run, args=(self,)).start()

    def browseMayaPython(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Browse mayapy"),
            cfg.mayapyPath.value,
            self.tr("Executable Files (*.exe);;All Files (*)"),
        )
        self.mayapyCard.setContent(path)
        qconfig.set(cfg.mayapyPath, path)

    def onMayaVersionChanged(self, text):
        if self.mayaVersionStr and cfg.mayapyPath.value:
            if not text:
                path = ""
            else:
                path = cfg.mayapyPath.value.replace(self.mayaVersionStr, text)
            self.mayapyCard.setContent(path)
            qconfig.set(cfg.mayapyPath, path)
        self.mayaVersionStr = text

    def browseNemoModule(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Browse Nemo Module"),
            cfg.nemoModulePath.value,
            self.tr("Maya Module Files (*.mod);;All Files (*)"),
        )
        self.nemoModuleCard.setContent(path)
        qconfig.set(cfg.nemoModulePath, path)

    def setup(self):
        self.layout = QVBoxLayout(self)

        self.optionMaya = ComboBoxSettingCard(
            cfg.mayaVersion,
            FIF.ROBOT,
            self.tr("Maya"),
            texts=["", "2018", "2019", "2020", "2022", "2023", "2024", "2025", "2026"],
        )
        self.mayaVersionStr = str(cfg.mayaVersion.value)
        self.optionMaya.comboBox.currentTextChanged.connect(self.onMayaVersionChanged)
        self.layout.addWidget(self.optionMaya)
        self.mayapyCard = PushSettingCard(
            self.tr("Browse"),
            FIF.FLAG,
            self.tr("Maya Python Path"),
            cfg.mayapyPath.value,
        )
        self.mayapyCard.clicked.connect(self.browseMayaPython)
        self.layout.addWidget(self.mayapyCard)

        self.switchAutoUpdate = SwitchSettingCard(
            FIF.UPDATE,
            self.tr("Check for updates when the application starts"),
            self.tr("The new version will be more sufficient and have more features"),
            configItem=cfg.checkUpdateAtStartUp,
        )
        self.layout.addWidget(self.switchAutoUpdate)

        self.switchUseNightly = SwitchSettingCard(
            FIF.DEVELOPER_TOOLS,
            self.tr("Use nightly beta version"),
            self.tr(
                "The nightly version is always the latest, but may be unstable. Be sure only using it for test purpose"
            ),
            configItem=cfg.useNightlyVersion,
        )
        self.layout.addWidget(self.switchUseNightly)

        self.nemoCard = PrimaryPushSettingCard(
            self.tr("Check Update"),
            FIF.INFO,
            self.tr("Nemo"),
            self.tr("Version: ") + " Unknown",
        )
        self.nemoCard.clicked.connect(self.checkNemoVersion)
        self.layout.addWidget(self.nemoCard)

        self.nemoModuleCard = PushSettingCard(
            self.tr("Browse"),
            FIF.EDIT,
            self.tr("Nemo Module Path"),
            cfg.nemoModulePath.value,
        )
        self.nemoModuleCard.clicked.connect(self.browseNemoModule)
        self.layout.addWidget(self.nemoModuleCard)

        self.hubCard = HyperlinkCard(
            "https://github.com/wuzhen42/NemoHub",
            self.tr("Contribute"),
            FIF.INFO,
            self.tr("Hub v") + str(self.currentHub),
            self.tr("Welcome to Contribute"),
        )
        self.layout.addWidget(self.hubCard)

        spacer = QSpacerItem(20, 20, QSizePolicy.Minimum, QSizePolicy.Expanding)
        self.layout.addItem(spacer)

        self.proxyCard = ProxySettingsCard(
            FIF.CLOUD,
            self.tr("Proxy"),
        )
        self.layout.addWidget(self.proxyCard)

    def _has_admin_privileges(self):
        if platform.system() != "Windows":
            return True
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
