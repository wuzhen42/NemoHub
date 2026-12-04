import datetime
import os
import socket
import subprocess

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QFrame, QVBoxLayout, QHBoxLayout, QTableWidgetItem
from qfluentwidgets import SettingCard, InfoBar, InfoBarPosition, TableWidget, PrimaryPushButton, PushButton, MessageBox, PrimaryPushSettingCard, CheckBox
from qfluentwidgets import FluentIcon as FIF

from app import utils, config
from app.api import ApiError
from app.license_store import AssignmentChanged, LicenseStore, PendingIssuance, as_datetime, next_month, read_license
from app.worker import Worker


class LicenseWidget(QFrame):
    sessionExpired = Signal()

    def __init__(self, api, parent=None):
        super().__init__(parent=parent)
        self.api = api
        self.seats = []
        self.allSeats = []
        self.seatData = None
        self.hostName = socket.gethostname()
        from app.fingerprint import getFingerprint
        self.machineID = getFingerprint() or None
        self.store = LicenseStore(api, utils.get_license_path(), self.machineID, self.hostName)
        self.worker = None
        self._expired = False
        self._reload_after = False
        self.setObjectName('License')
        self.setup()
        self.getSeatLicense()
        self.fetchSeatLicense()
        QApplication.instance().applicationStateChanged.connect(self._application_state_changed)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_if_visible()

    def _application_state_changed(self, state):
        if state == Qt.ApplicationActive:
            self._refresh_if_visible()

    def _refresh_if_visible(self):
        if self.isVisible() and self.worker is None and QApplication.activeModalWidget() is None:
            self.fetchSeatLicense()

    def _error(self, error):
        if isinstance(error, ApiError) and error.status == 401:
            self._expired = True
            text = self.tr('Your session has expired. Please sign in again. Your offline license is unchanged.')
        elif isinstance(error, ApiError) and error.status == 403:
            text = self.tr('This operation is not allowed or no allocated months remain. Contact your studio administrator.') if self.api.is_subaccount else str(error)
        elif isinstance(error, ApiError) and error.status == 404 and str(error) == 'Not Found':
            text = self.tr('This server is missing this license feature. Please ask your administrator to update the server.')
        elif isinstance(error, AssignmentChanged):
            text = self.tr('The machine assignment changed. Please try again. A new activation costs one month; your offline file is unchanged.')
        elif isinstance(error, PendingIssuance):
            text = self.tr('The previous request is not confirmed. Download the current license or retry the same operation. A retry will reuse the original request to avoid spending another month.')
            text += '\n' + str(error)
        else:
            text = str(error)
        if isinstance(error, ApiError) and error.status == 409:
            self._reload_after = True
        InfoBar.error(title=self.tr('License request failed'), content=text, orient=Qt.Horizontal,
                      isClosable=True, position=InfoBarPosition.TOP, duration=-1, parent=self)

    def _run(self, operation, success, reload=False):
        if self.worker is not None:
            return
        self._success_callback = success
        self._reload_after = False
        self._reload_on_success = reload
        self.worker = Worker(operation, self)
        self.worker.succeeded.connect(self._succeeded)
        self.worker.failed.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.updateLicenseCard()
        self.worker.start()

    def _succeeded(self, result):
        try:
            self._success_callback(result)
            self._reload_after = self._reload_on_success
        except Exception as exc:
            self._error(exc)

    def _finished(self):
        self.worker.deleteLater()
        self.worker = None
        self.updateLicenseCard()
        if self._expired:
            self._expired = False
            self.sessionExpired.emit()
        elif self._reload_after:
            self.fetchSeatLicense()

    def selectedSeat(self):
        row = self.tableSeats.currentRow()
        return self.seats[row] if 0 <= row < len(self.seats) else None

    def fetchSeatLicense(self):
        self._run(self.api.licenses, self._show_seats)

    @staticmethod
    def _is_spent(seat, now):
        expires = as_datetime(seat.get('expired_at') or seat.get('to_renew_at'))
        return seat['months'] <= 0 and bool(not expires or expires <= now)

    @staticmethod
    def _is_active_period(seat, now):
        renew_by = as_datetime(seat.get('to_renew_at'))
        return bool(renew_by and renew_by > now)

    def _show_seats(self, seats):
        previous = self.selectedSeat()
        selected_id = previous['id'] if previous else (self.seatData or {}).get('seat_id')
        self.allSeats = sorted(seats, key=lambda seat: seat['id'])
        self.seats = self.allSeats
        if not self.api.is_subaccount:
            # Expired seats with no months left cannot be used again; hide them unless asked.
            now = datetime.datetime.now(datetime.timezone.utc)
            spent = sum(self._is_spent(seat, now) for seat in self.allSeats)
            self.checkShowExpired.setText(self.tr('Show expired ({count})').format(count=spent))
            self.checkShowExpired.setVisible(spent > 0)
            if not self.checkShowExpired.isChecked():
                self.seats = [seat for seat in self.allSeats if not self._is_spent(seat, now)]
        self.tableSeats.blockSignals(True)
        self.tableSeats.setRowCount(len(self.seats))
        selected_row = None
        for row, seat in enumerate(self.seats):
            dates = [as_datetime(seat.get(key)) for key in ('refresh_at', 'to_renew_at', 'expired_at')]
            fingerprint = seat.get('fingerprint')
            if fingerprint != self.machineID and self.store.matches_machine(fingerprint):
                fingerprint = self.tr('This machine ({fingerprint})').format(fingerprint=fingerprint)
            values = [seat.get('hostname') or '—', seat['product'], seat['pack'],
                      self.tr('{} Months').format(seat['months']),
                      *[value.astimezone().strftime('%Y-%m-%d') if value else '—' for value in dates],
                      fingerprint or '—']
            for column, value in enumerate(values):
                self.tableSeats.setItem(row, column, QTableWidgetItem(value))
            if seat['id'] == selected_id:
                selected_row = row
        if selected_row is not None:
            self.tableSeats.selectRow(selected_row)
        elif self.seats:
            self.tableSeats.selectRow(0)
        self.tableSeats.blockSignals(False)
        self.tableSeats.resizeColumnsToContents()
        for column in range(self.tableSeats.columnCount()):
            heading = self.tableSeats.horizontalHeaderItem(column).text()
            width = self.tableSeats.fontMetrics().horizontalAdvance(heading) + 40
            self.tableSeats.setColumnWidth(column, max(width, self.tableSeats.columnWidth(column)))
        if self.api.is_studio_owner:
            self.infoCard.setContent(self.tr('Use a studio subaccount to activate a license. Your main account can still use conversion and task services.'))
        self.updateLicenseCard()

    def getSeatLicense(self):
        self.seatData = None
        renew_by = None
        try:
            if os.path.exists(self.store.path):
                data = read_license(self.store.path)
                if self.store.matches_machine(data['machine']):
                    renew_by = as_datetime(data.get('to_renew_at'))
                    self.seatData = data
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
            self._error(exc)
        self.licenseCard.setContent(self.tr('Machine: ') + (self.machineID or self.tr('Unknown')))
        if renew_by:
            self.licenseCard.setTitle(self.tr('License') + ' | ' + self.tr('Renew by: {date}').format(date=renew_by.astimezone().strftime('%Y-%m-%d %H:%M')))
        else:
            self.licenseCard.setTitle(self.tr('License') + ' | ' + self.tr('No License Found'))
        self.updateLicenseCard()

    def _confirm(self, title, text):
        return MessageBox(title, text, self.window()).exec()

    def _confirm_overwrite(self, seat):
        if not self.seatData or self.seatData['seat_id'] == seat['id']:
            return True
        return self._confirm(self.tr('Replace local license'), self.tr(
            'Replace the local license from another seat?'
        ))

    def _saved(self, data):
        self.getSeatLicense()
        InfoBar.success(title=self.tr('License saved'), content=self.tr('The license is saved locally and can be used offline until its renewal deadline.'),
                        orient=Qt.Horizontal, isClosable=True, position=InfoBarPosition.TOP, duration=5000, parent=self)

    def activateSeatLicense(self):
        seat = self.selectedSeat()
        if not seat or not self.machineID or self.worker or self.api.is_studio_owner:
            return
        now = datetime.datetime.now(datetime.timezone.utc)
        renew_by = as_datetime(seat.get('to_renew_at'))
        if self.store.matches_machine(seat.get('fingerprint')):
            if self.api.is_subaccount and renew_by and renew_by > now:
                self.downloadLicense()
            return
        if seat['months'] <= 0:
            return
        replacement = bool(seat.get('fingerprint') or seat.get('hostname'))
        if not self.api.is_subaccount and replacement:
            if self._is_active_period(seat, now):
                self._error(ApiError(403, self.tr(
                    'This seat is assigned to another machine until {date}. Click Clear, then Activate to transfer now using one month (remaining days are not transferred; email contact@nemopuppet.com afterward for credit compensation).'
                ).format(date=renew_by.astimezone().strftime('%Y-%m-%d'))))
            else:
                self._error(ApiError(403, self.tr('This seat is assigned to another machine. Click Clear, then Activate to use it on this machine.')))
            return
        if not self._confirm_overwrite(seat):
            return
        text = self.tr(
            'Activate on this machine for one month?\n'
            'Available balance: {months} month(s).'
        ).format(months=seat['months'])
        if replacement and self.api.is_subaccount:
            text += '\n\n' + self.tr(
                'The new period starts today. The old offline license stays valid until its renewal deadline.\n'
                'Remaining days are not transferred; email contact@nemopuppet.com afterward for credit compensation.'
            )
        if self._confirm(self.tr('Activate License'), text):
            self._run(lambda: self.store.issue('activate', seat, replace_machine=replacement), self._saved, reload=True)

    def downloadLicense(self):
        seat = self.selectedSeat()
        if seat and self._confirm_overwrite(seat):
            self._run(lambda: self.store.download(seat), self._saved, reload=True)

    def refreshSeatLicense(self):
        seat = self.selectedSeat()
        if not seat or self.worker or self.api.is_studio_owner or seat['months'] <= 0:
            return
        now = datetime.datetime.now(datetime.timezone.utc)
        renew_by = as_datetime(seat.get('to_renew_at'))
        if not self.store.matches_machine(seat.get('fingerprint')) or not renew_by or renew_by > now:
            return
        if not self._confirm_overwrite(seat):
            return
        end = next_month(now)
        text = self.tr('Use one month to renew until {date}?').format(date=end.astimezone().strftime('%Y-%m-%d'))
        if self._confirm(self.tr('Refresh License'), text):
            self._run(lambda: self.store.issue('refresh', seat), self._saved, reload=True)

    def retryPendingLicense(self):
        try:
            pending = self.store.pending()
            if not pending:
                return
            seat = next((item for item in self.seats if item['id'] == pending['payload']['seat']), None)
            if not seat:
                raise PendingIssuance(self.tr('Sign in with the original subaccount and reopen the License tab to recover this request.'))
            text = self.tr(
                'Retry this request?\n'
                'An already-issued license will be downloaded without another charge.'
            )
            if self._confirm_overwrite(seat) and self._confirm(self.tr('Retry pending request'), text):
                self._run(lambda: self.store.issue(pending['action'], seat), self._saved, reload=True)
        except Exception as exc:
            self._error(exc)

    def deactivateSeatLicense(self):
        seat = self.selectedSeat()
        if (not seat or self.api.is_studio_owner or self.worker
                or not (seat.get('fingerprint') or seat.get('hostname'))):
            return
        now = datetime.datetime.now(datetime.timezone.utc)
        active = self._is_active_period(seat, now)
        if active and seat['months'] <= 0:
            return
        if active:
            text = self.tr(
                'Clear the assignment on {machine}?\n'
                'You can transfer mid-month, but remaining days will NOT be transferred. Activating on another machine starts a new period.\n'
                'A matching local file is removed. Other offline copies stay valid until renewal.\n'
                'You can email contact@nemopuppet.com afterward to request credit compensation.'
            ).format(machine=seat.get('hostname') or self.tr('Unknown'))
        else:
            text = self.tr(
                'Clear the expired assignment on {machine}?\n'
                'Unused months stay. Activating on a machine will start a new month.\n'
                'A matching local file is removed.'
            ).format(machine=seat.get('hostname') or self.tr('Unknown'))
        if self._confirm(self.tr('Clear license assignment'), text):
            self._run(lambda: self.store.deactivate(seat), lambda _: self.getSeatLicense(), reload=True)

    def updateLicenseCard(self):
        seat = self.selectedSeat()
        ready = bool(seat and self.machineID and self.worker is None and not self.api.is_studio_owner)
        same = bool(seat and self.store.matches_machine(seat.get('fingerprint')))
        balance = bool(seat and seat['months'] > 0)
        now = datetime.datetime.now(datetime.timezone.utc)
        renew_by = as_datetime(seat.get('to_renew_at')) if seat else None
        renew_allowed = bool(renew_by and renew_by <= now)
        active = bool(seat and self._is_active_period(seat, now))
        assigned = bool(seat and (seat.get('fingerprint') or seat.get('hostname')))
        can_clear = assigned and (balance or not active)
        self.buttonActivate.setEnabled(ready and balance and not same)
        self.buttonRetry.setVisible(self.api.is_subaccount and self.store.pending_path.exists())
        self.buttonRetry.setEnabled(self.worker is None)
        self.buttonRefresh.setEnabled(ready and same and balance and renew_allowed)
        # Clearing an owned assignment requires neither the old machine nor a
        # local file (or even a fingerprint for this computer).
        self.buttonDeactivate.setEnabled(can_clear and self.worker is None
                                         and not self.api.is_studio_owner)
        if assigned and active and not balance:
            date = renew_by.astimezone().strftime('%Y-%m-%d')
            if self.api.is_subaccount:
                tip = self.tr(
                    'Active until {date} with 0 months left. Ask your studio administrator to allocate another month, or email contact@nemopuppet.com for credit compensation.'
                ).format(date=date)
            else:
                tip = self.tr(
                    'Active until {date} with 0 months left. Mid-month transfer requires 1 month; purchase another month or email contact@nemopuppet.com for credit compensation.'
                ).format(date=date)
            self.buttonDeactivate.setToolTip(tip)
        else:
            self.buttonDeactivate.setToolTip('')
        if assigned and not same and active and not balance:
            date = renew_by.astimezone().strftime('%Y-%m-%d')
            machine = seat.get('hostname') or self.tr('Unknown')
            if self.api.is_subaccount:
                tip = self.tr(
                    '0 allocated months remaining. Bound to {machine} until {date}. Ask your studio administrator to allocate another month, or email contact@nemopuppet.com for credit compensation.'
                ).format(machine=machine, date=date)
            else:
                tip = self.tr(
                    '0 months remaining. Bound to {machine} until {date}. Mid-month transfer uses 1 month (remaining days are not transferred); email contact@nemopuppet.com for credit compensation.'
                ).format(machine=machine, date=date)
            self.buttonActivate.setToolTip(tip)
        else:
            self.buttonActivate.setToolTip('')
        self.buttonDownload.setEnabled(same and self.worker is None)

    def showLicenseFileInFolder(self):
        path = str(self.store.path.parent) if self.store.path.exists() else config.get_config_dir()
        if os.name == 'nt':
            os.startfile(path)
        else:
            subprocess.Popen(['xdg-open', path])

    def setup(self):
        self.layout = QVBoxLayout(self)
        self.infoCard = SettingCard(FIF.INFO, self.tr('How Seat Licenses Work'),
            self.tr('Each activation or renewal uses one month offline until Renew by. You can transfer machines anytime,\nbut remaining days are not transferred (costs 1 month). Email contact@nemopuppet.com for credit compensation.'))
        self.infoCard.contentLabel.setWordWrap(True)
        self.infoCard.vBoxLayout.setAlignment(self.infoCard.contentLabel, Qt.Alignment())
        self.infoCard.hBoxLayout.setStretch(2, 1)
        self.infoCard.hBoxLayout.setStretch(self.infoCard.hBoxLayout.count() - 1, 0)
        self.infoCard.setFixedHeight(100)
        self.layout.addWidget(self.infoCard)
        self.layout.addWidget(SettingCard(FIF.GLOBE, self.tr('Host Name'), self.hostName))
        self.licenseCard = PrimaryPushSettingCard(self.tr('Show in Folder'), FIF.FINGERPRINT, self.tr('License'), self.tr('Machine: ') + (self.machineID or self.tr('Unknown')))
        self.licenseCard.clicked.connect(self.showLicenseFileInFolder)
        self.layout.addWidget(self.licenseCard)
        self.tableSeats = TableWidget(self)
        self.tableSeats.setBorderVisible(True)
        self.tableSeats.setWordWrap(False)
        self.tableSeats.verticalHeader().hide()
        self.tableSeats.setSelectionBehavior(TableWidget.SelectRows)
        self.tableSeats.setSelectionMode(TableWidget.SingleSelection)
        self.tableSeats.setEditTriggers(TableWidget.NoEditTriggers)
        self.tableSeats.setColumnCount(8)
        self.tableSeats.setHorizontalHeaderLabels([self.tr('Name'), self.tr('Product'), self.tr('Pack'), self.tr('Balance'), self.tr('Period starts'), self.tr('Renew by'), self.tr('Expires'), self.tr('Machine')])
        self.tableSeats.itemSelectionChanged.connect(self.updateLicenseCard)
        self.layout.addWidget(self.tableSeats)
        buttons = QHBoxLayout()
        self.checkShowExpired = CheckBox(self.tr('Show expired'))
        self.checkShowExpired.setVisible(False)
        self.checkShowExpired.toggled.connect(lambda _: self._show_seats(self.allSeats))
        buttons.addWidget(self.checkShowExpired)
        self.buttonRetry = PushButton(self.tr('Retry pending request'))
        self.layout.addWidget(self.buttonRetry)
        self.buttonRetry.clicked.connect(self.retryPendingLicense)
        self.buttonRefresh = PushButton(self.tr('Refresh'))
        self.buttonDownload = PushButton(self.tr('Download'))
        self.buttonDeactivate = PrimaryPushButton(self.tr('Clear'))
        self.buttonActivate = PrimaryPushButton(self.tr('Activate'))
        for button in (self.buttonRefresh, self.buttonDownload, self.buttonDeactivate, self.buttonActivate):
            buttons.addWidget(button)
        self.buttonDeactivate.setVisible(not self.api.is_studio_owner)
        self.buttonRefresh.clicked.connect(self.refreshSeatLicense)
        self.buttonDownload.clicked.connect(self.downloadLicense)
        self.buttonDeactivate.clicked.connect(self.deactivateSeatLicense)
        self.buttonActivate.clicked.connect(self.activateSeatLicense)
        self.layout.addLayout(buttons)
