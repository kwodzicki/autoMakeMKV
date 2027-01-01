import logging
import signal
import sys
import argparse
from collections.abc import Sequence

from PyQt5 import QtWidgets
from PyQt5 import QtCore
from PyQt5 import QtGui

from .. import LOG, STREAM, ROTFILE, NAME, APP_ICON, TRAY_ICON, SETTINGS
from . import metadata
from . import progress
from . import dialogs
from ..ripper import DiscHandler
from ..watchdogs import RUNNING

if sys.platform.startswith('linux'):
    from ..watchdogs import linux as disc_watchdog
elif sys.platform.startswith('win'):
    from ..watchdogs import windows as disc_watchdog
else:
    raise Exception(f"Platform '{sys.platform}' not currently supported!")

# Signals that quit the app; from Ctrl-C, logging out or shutting down, and
# closing the terminal. The last one does not exist on Windows
SIGNALS = ('SIGINT', 'SIGTERM', 'SIGHUP')
SIGNAL_POLL = 500  # Time between checks for signals; milliseconds


class SystemTray(QtWidgets.QSystemTrayIcon):
    """
    System tray class

    """

    def __init__(self, app, name=NAME, cleanup: bool = True):

        super().__init__(QtGui.QIcon(str(TRAY_ICON)), app)

        self.setToolTip(NAME)
        self.__log = logging.getLogger(__name__)
        self._name = name
        self._settingsInfo = None
        self._app = app
        self._menu = QtWidgets.QMenu()

        self.metadata = None
        self._question = None  # Only set while asking about quitting
        self._stopping = False

        self._label = QtWidgets.QAction(self._name)
        self._label.setEnabled(False)
        self._menu.addAction(self._label)

        self._menu.addSeparator()

        self._settings = QtWidgets.QAction('Settings')
        self._settings.triggered.connect(self.settings_widget)
        self._menu.addAction(self._settings)

        # self._metadata = QtWidgets.QAction('Metadata Editor')
        # self._metadata.triggered.connect(self.metadata_widget)
        # self._menu.addAction(self._metadata)

        self._menu.addSeparator()

        self._quit = QtWidgets.QAction('Quit')
        self._quit.triggered.connect(self.quit)
        self._menu.addAction(self._quit)

        self.setContextMenu(self._menu)
        self.setVisible(True)

        self.progress = progress.ProgressDialog()
        self.watchdog = disc_watchdog.Watchdog(
            self.progress,
            cleanup=cleanup,
        )
        self.watchdog.start()

        # Python can only handle signals while running python code, which does
        # not happen while waiting for events. So, this also makes that happen
        self._signal_timer = QtCore.QTimer()
        self._signal_timer.timeout.connect(self.check_signals)
        self._signal_timer.start(SIGNAL_POLL)

        # Set up check of output directory exists to run right after event
        # loop starts
        QtCore.QTimer.singleShot(
            0,
            self.settings_load_check,
        )

    def settings_widget(self, *args, **kwargs):

        self.__log.debug('opening settings')
        settings_widget = dialogs.SettingsDialog()
        if settings_widget.exec_():
            SETTINGS.save()
        elif settings_widget.changed:
            SETTINGS.cancel()

    def metadata_widget(self, *args, **kwargs):
        """
        Open metadata or bring to focus

        If the metadata attribute is not None, then try to pull focus of
        dialog. Otherwise, we open a new dialog

        """

        if self.metadata is not None:
            self.metadata.setFocus()
            return

        self.metadata = metadata.DiscMetadataEditor(
            '',
            '',
            SETTINGS.dbdir,
        )
        self.metadata.finished.connect(self.metadata_close)

    def metadata_close(self, *args, **kwargs):
        """Run when metadata dialog close for cleanup"""

        self.metadata.deleteLater()
        self.metadata = None

    @QtCore.pyqtSlot()
    def check_signals(self) -> None:
        """Quit if asked to by a signal; see handle_signals()"""

        if RUNNING.is_set():
            self.stop()

    def quit(self, *args, force: bool = False) -> None:
        """
        Quit after asking the user

        Keyword arguments:
            force (bool): If set, then quit without asking

        """

        if force:
            self.stop()
            return

        if self._question is not None:  # Already asking
            self._question.raise_()
            return

        text = "Are you sure you want to quit?"
        if self.watchdog.ripping:
            text = f"{text}\n\nRips that are running will be cancelled."

        msg = QtWidgets.QMessageBox()
        msg.setIcon(QtWidgets.QMessageBox.Warning)
        msg.setText(text)
        msg.setWindowTitle(f"{self._name} Quit")
        msg.setStandardButtons(
            QtWidgets.QMessageBox.Yes
            | QtWidgets.QMessageBox.No
        )
        if self._ask(msg) != QtWidgets.QMessageBox.Yes:
            return

        # Backups can finish, or be deleted, while waiting for the answer. So,
        # only those that were shown to the user can be deleted
        handlers = self.watchdog.finished_backups
        if len(handlers) == 0:
            self.stop()
            return

        res = self._ask(
            dialogs.FinishedBackups([obj.backup_path for obj in handlers])
        )
        if res == dialogs.FinishedBackups.KEEP:
            self.stop()
        elif res == dialogs.FinishedBackups.DELETE:
            self.stop(delete=handlers)

    def _ask(self, question: QtWidgets.QDialog) -> int:
        """
        Open a question about quitting and wait for the answer

        Arguments:
            question (QDialog): The question to ask

        Returns:
            int: Result of the dialog

        """

        self._question = question
        res = question.exec_()
        self._question = None
        return res

    def stop(self, delete: Sequence[DiscHandler] = ()) -> None:
        """
        Stop everything and quit the app

        Windows are hidden first, as nothing responds while waiting for threads
        to stop. Any that are waiting for an answer are closed by Qt.

        Keyword arguments:
            delete (Sequence): Handlers to delete the finished backup of

        """

        if self._stopping:
            return

        self.__log.info('Quitting program')
        self._stopping = True
        self._signal_timer.stop()
        for widget in self._app.topLevelWidgets():
            widget.hide()
        self.hide()

        self.watchdog.quit(delete=delete)
        self._app.quit()

    def settings_load_check(self):
        """
        Check that video output directory exists

        """

        SETTINGS.load()

        dirs = {
            'outdir': 'Output',
            'dbdir': 'Database',
        }
        for key, lname in dirs.items():
            if RUNNING.is_set():  # Quit while a dialog was open
                return

            val = getattr(SETTINGS, key)
            if val.is_dir():
                continue

            dlg = dialogs.MissingDirDialog(str(val), lname)
            if not dlg.exec_():
                self.quit(force=True)
                return

            path = QtWidgets.QFileDialog.getExistingDirectory(
                QtWidgets.QDialog(),
                f'{self._name}: Select {lname} Folder',
            )
            if path != '':
                setattr(SETTINGS, key, path)
                SETTINGS.save()
                continue

            self.settings_load_check()


def handle_signals() -> None:
    """
    Quit cleanly when asked to by a signal, such as from Ctrl-C

    Signals that are ignored are left alone, as is the case for closing the
    terminal if the app was started using nohup.

    """

    for name in SIGNALS:
        signum = getattr(signal, name, None)
        if signum is None or signal.getsignal(signum) == signal.SIG_IGN:
            continue
        # Only set event as can run at any time; SystemTray checks for it
        signal.signal(signum, lambda *args: RUNNING.set())


def cli():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        '--loglevel',
        type=str,
        default="30",
        help=(
            'Set logging level, can be string logging level '
            '(e.g., info, WARNING, etc) or a number (e.g., 20 for INFO).'
        ),
    )

    parser.add_argument(
        '--no-cleanup',
        action='store_true',
        help='If set, then any disc backups will NOT be cleaned up.',
    )

    args = parser.parse_args()

    # Parse loglevel argument
    loglevel = args.loglevel
    if loglevel.isdigit():
        loglevel = int(loglevel)
    else:
        loglevel = getattr(logging, loglevel.upper())

    ROTFILE.setLevel(loglevel)
    STREAM.setLevel(loglevel)
    LOG.addHandler(STREAM)

    handle_signals()
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(NAME)
    app.setWindowIcon(QtGui.QIcon(str(APP_ICON)))
    app.setQuitOnLastWindowClosed(False)
    _ = SystemTray(app, cleanup=not args.no_cleanup)
    res = app.exec_()
    sys.exit(res)
