from functools import partial
from pathlib import Path

from PyQt5 import QtWidgets
from PyQt5 import QtCore

from .. import NAME, SETTINGS, LINESEP
from ..path_utils import CONVENTIONS
from ..utils import get_size
from . import widgets

GIGABYTE = 10**9


class MissingDirDialog(QtWidgets.QDialog):
    def __init__(self, outdir: str, dtype: str, name: str = NAME):
        super().__init__()

        self._name = name
        self.setWindowTitle(f"{self._name}: {dtype} Directory Missing!")

        QBtn = QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Abort

        self.buttonBox = QtWidgets.QDialogButtonBox(QBtn)
        self.buttonBox.accepted.connect(self.accept)
        self.buttonBox.rejected.connect(self.reject)

        self.layout = QtWidgets.QVBoxLayout()
        message = (
            "Could not find the requested output directory: ",
            LINESEP,
            outdir,
            LINESEP,
            "Would you like to select a new one?",
        )
        message = QtWidgets.QLabel(
            LINESEP.join(message)
        )
        self.layout.addWidget(message)
        self.layout.addWidget(self.buttonBox)
        self.setLayout(self.layout)


class BackupExists(QtWidgets.QDialog):
    """
    Ask if an existing backup should be used

    The result is one of the values below. Closing the window, or pressing
    escape, is not the same as either button, so that never costs a backup.

    """

    CANCEL = QtWidgets.QDialog.Rejected
    USE_EXISTING = QtWidgets.QDialog.Accepted
    USE_DISC = 2  # Create new backup or rip from disc

    def __init__(self, output: Path, name: str = NAME, single: bool = False):
        """
        Arguments:
            output (Path): Path to the existing backup

        Keyword arguments:
            name (str): Name of the application
            single (bool): If set, then only one title is to be ripped. So,
                the other option is to rip from disc, not to create a backup

        """

        super().__init__()

        self._name = name
        self.setWindowTitle(f"{self._name}: {output} Backup exists!")

        self.buttonBox = QtWidgets.QDialogButtonBox()

        # Create custom buttons
        use_existing = QtWidgets.QPushButton("Use Existing")
        use_existing.setToolTip(
            "Extract titles from existing backup. "
            "May fail if backup was incomplete"
        )

        if single:
            other = QtWidgets.QPushButton("Rip From Disc")
            other.setToolTip("Rip title from the disc and keep the backup")
            question = (
                "or would you like to rip the title from the disc "
                "(Rip From Disc)?"
            )
        else:
            other = QtWidgets.QPushButton("Create New Backup")
            other.setToolTip("Remove old existing backup and create new one")
            question = (
                "or would you like to create a fresh backup "
                "(Create New Backup)?"
            )

        # Add buttons to the button box with specific roles
        self.buttonBox.addButton(
            use_existing,
            QtWidgets.QDialogButtonBox.AcceptRole,
        )
        self.buttonBox.addButton(
            other,
            QtWidgets.QDialogButtonBox.RejectRole,
        )

        self._disc_button = other

        # Connect signals; rejected is only from the button, not from closing
        self.buttonBox.accepted.connect(self.accept)
        self.buttonBox.rejected.connect(partial(self.done, self.USE_DISC))

        self.layout = QtWidgets.QVBoxLayout()
        message = (
            "It looks like there may already be a backup image at:",
            LINESEP,
            str(output),
            LINESEP,
            "Would you like to try to extract titles from it (Use Existing)",
            question,
        )
        message = QtWidgets.QLabel(
            LINESEP.join(message)
        )
        self.layout.addWidget(message)
        self.layout.addWidget(self.buttonBox)
        self.setLayout(self.layout)

    def set_disc(self, present: bool) -> None:
        """Turn the button that needs the disc on or off"""

        self._disc_button.setEnabled(present)


class FinishedBackups(QtWidgets.QDialog):
    """
    Ask what to do with finished backups when quitting

    The result is one of the values below. Closing the window, or pressing
    escape, is the same as cancel, so that never costs a backup or a rip.

    """

    CANCEL = QtWidgets.QDialog.Rejected  # Do not quit
    KEEP = QtWidgets.QDialog.Accepted
    DELETE = 2

    def __init__(self, backups: list[Path], name: str = NAME):
        """
        Arguments:
            backups (list): Path to each of the finished backups

        Keyword arguments:
            name (str): Name of the application

        """

        super().__init__()

        self.setWindowTitle(f"{name}: Keep finished backups?")

        keep = QtWidgets.QPushButton("Keep")
        keep.setToolTip("Quit and keep the backups to use later")
        delete = QtWidgets.QPushButton("Delete")
        delete.setToolTip("Quit and delete the backups listed here")
        cancel = QtWidgets.QPushButton("Cancel")
        cancel.setToolTip("Do not quit; rips will carry on")

        self.buttonBox = QtWidgets.QDialogButtonBox()
        self.buttonBox.addButton(keep, QtWidgets.QDialogButtonBox.AcceptRole)
        self.buttonBox.addButton(
            delete,
            QtWidgets.QDialogButtonBox.DestructiveRole,
        )
        self.buttonBox.addButton(cancel, QtWidgets.QDialogButtonBox.RejectRole)

        self.buttonBox.accepted.connect(self.accept)
        self.buttonBox.rejected.connect(self.reject)
        delete.clicked.connect(lambda *args: self.done(self.DELETE))

        folders = '\n'.join(
            f"{path.parent} ({get_size(path) / GIGABYTE:.1f} GB)"
            for path in backups
        )
        message = QtWidgets.QLabel(
            "These backups are finished, but are still being used:\n\n"
            f"{folders}\n\n"
            "Would you like to keep them? If so, you can use them the next "
            "time\nthat you insert the disc (Use Existing)."
        )

        self.layout = QtWidgets.QVBoxLayout()
        self.layout.addWidget(message)
        self.layout.addWidget(self.buttonBox)
        self.setLayout(self.layout)

        # Do not rely on the order of the buttons, as enter must never delete
        keep.setDefault(True)
        keep.setFocus()


class MyQDialog(QtWidgets.QDialog):
    """
    Overload done() and new signal

    Create a new FINISHED signal that will pass bot the result code and
    the dev device. This signal is emitted in the overloaded done() method.

    """

    # The dev device and the result code
    FINISHED = QtCore.pyqtSignal(int)

    def __init__(
        self,
        *args,
        timeout: int | float | None = None,
        timeout_code: int | None = None,
        timeout_fmt: str | None = None,
        **kwargs,
    ):
        """
        Keyword arguments:
            timeout (int, float): Amount of time to wait before window auto
                closes. If timeout is set, then both timeout_code and
                timeout_fmt must also be set.
            timeout_code (int): Code to return IF window times out
            timeout_fmt (str): Format string for updating when the window
                will close

        """

        super().__init__(**kwargs)

        self._timer = None
        self._timeout = timeout
        self._timeout_code = timeout_code
        self._timeout_fmt = timeout_fmt

        if (
            self.timeout is not None
            and (self.timeout_code is None or self.timeout_fmt is None)
        ):
            raise ValueError(
                "If 'timeout' is set, then MUST set "
                "'timeout_code' and 'timeout_fmt'!!!"
            )

        self.timeout_label = QtWidgets.QLabel()

    @property
    def timeout(self) -> int | float | None:
        return self._timeout

    @property
    def timeout_code(self) -> int | None:
        return self._timeout_code

    @property
    def timeout_fmt(self) -> str | None:
        return self._timeout_fmt

    def start_timer(self):
        self._timer = QtCore.QTimer()
        self._timer.timeout.connect(self._message_timeout)
        self._timer.start(1000)

    def stop_timer(self):
        if self._timer is not None:
            self._timer.stop()

    def _message_timeout(self):
        """
        Run in time to auto close window

        """

        self._timeout -= 1
        if self._timeout > 0:
            self.timeout_label.setText(
                self.timeout_fmt.format(self._timeout)
            )
            return
        self.stop_timer()
        self.done(self.timeout_code)

    def keyPressEvent(self, event):
        """Overload key press to ignore escape key"""

        if event.key() == QtCore.Qt.Key_Escape:
            return

        super().keyPressEvent(event)

    def done(self, arg):

        super().done(arg)
        self.FINISHED.emit(self.result())


class DiscHashFailure(MyQDialog):
    """
    Dialog for when rip fails

    """

    def __init__(self, device: Path, mnt: Path | None, name: str = NAME):
        super().__init__()

        self._name = name
        self.setWindowTitle(f"{self._name}: Failed to get Disc Hash!")

        QBtn = QtWidgets.QDialogButtonBox.Ok

        self.buttonBox = QtWidgets.QDialogButtonBox(QBtn)
        self.buttonBox.accepted.connect(self.accept)

        self.layout = QtWidgets.QVBoxLayout()
        message = QtWidgets.QLabel(
            f"Failed to compute disc hash for {device}\n\n"
            f"Mount point: \n{mnt}"
        )
        self.layout.addWidget(message)
        self.layout.addWidget(self.buttonBox)
        self.setLayout(self.layout)


class RipFailure(MyQDialog):
    """
    Dialog for when fail to get disc hash

    """

    def __init__(self, device: Path, fname: Path, name: str = NAME):
        super().__init__()

        self._name = name
        self.setWindowTitle(f"{self._name}: Rip Failed!")

        QBtn = QtWidgets.QDialogButtonBox.Ok

        self.buttonBox = QtWidgets.QDialogButtonBox(QBtn)
        self.buttonBox.accepted.connect(self.accept)

        self.layout = QtWidgets.QVBoxLayout()
        message = QtWidgets.QLabel(
            f"Rip failed for {device}\n\n"
            f"Failed to create file:\n{fname}"
        )
        self.layout.addWidget(message)
        self.layout.addWidget(self.buttonBox)
        self.setLayout(self.layout)


class RipSuccess(MyQDialog):
    """
    Timed Dialog for when rip success

    """

    def __init__(self, device: Path, fname: Path, name: str = NAME):
        super().__init__(
            timeout=30,
            timeout_code=0,
            timeout_fmt="Window will automatically close in {:>4d} seconds",
        )

        self._name = name
        self.setWindowTitle(f"{self._name}: Rip Success!")

        QBtn = QtWidgets.QDialogButtonBox.Ok

        self.buttonBox = QtWidgets.QDialogButtonBox(QBtn)
        self.buttonBox.accepted.connect(self.accept)

        self.layout = QtWidgets.QVBoxLayout()
        message = QtWidgets.QLabel(
            f"Rip success for {device}\n\n"
            f"Created file:\n{fname}"
        )
        self.layout.addWidget(message)
        self.layout.addWidget(self.timeout_label)
        self.layout.addWidget(self.buttonBox)
        self.setLayout(self.layout)
        self.start_timer()


class SettingsDialog(QtWidgets.QDialog):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        layout = QtWidgets.QVBoxLayout()

        self.widget = SettingsWidget()

        buttons = (
            QtWidgets.QDialogButtonBox.Save
            | QtWidgets.QDialogButtonBox.Cancel
        )
        button_box = QtWidgets.QDialogButtonBox(buttons)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)

        layout.addWidget(self.widget)
        layout.addWidget(button_box)

        self.setLayout(layout)

    @QtCore.pyqtProperty(bool)
    def changed(self) -> bool:
        return self.widget.changed


class SettingsWidget(QtWidgets.QWidget):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.changed = False

        self.outdir = widgets.PathSelector('Output Location:')
        self.dbdir = widgets.PathSelector('Database Location:')

        self.outdir.setToolTip(
            "Sets the directory/folder where titles are extracted to"
        )

        self.dbdir.setToolTip(
            "Sets the directory/folder where database JSON files are located"
        )

        self.convention_label = QtWidgets.QLabel('Output naming convention')
        self.convention = QtWidgets.QComboBox()
        self.convention.addItems(CONVENTIONS)

        radio_layout = QtWidgets.QVBoxLayout()
        self.features = QtWidgets.QRadioButton("Only Features")
        self.extras = QtWidgets.QRadioButton("Only Extras")
        self.everything = QtWidgets.QRadioButton("All Titles")
        radio_layout.addWidget(
            QtWidgets.QLabel('Titles to Extract')
        )
        radio_layout.addWidget(self.features)
        radio_layout.addWidget(self.extras)
        radio_layout.addWidget(self.everything)
        radio_widget = QtWidgets.QWidget()
        radio_widget.setLayout(radio_layout)

        # Set default values
        self.outdir.setText(str(SETTINGS.outdir))
        self.dbdir.setText(str(SETTINGS.dbdir))
        self.features.setChecked(True)
        self.everything.setChecked(SETTINGS.everything)
        self.extras.setChecked(SETTINGS.extras)
        idx = self.convention.findText(SETTINGS.convention)
        if idx != -1:
            self.convention.setCurrentIndex(idx)

        # Connect changes
        self.outdir.connectChanged(self.update_outdir)
        self.dbdir.connectChanged(self.update_dbdir)
        self.convention.currentTextChanged.connect(self.update_convention)
        self.features.clicked.connect(self.update_titles)
        self.extras.clicked.connect(self.update_titles)
        self.everything.clicked.connect(self.update_titles)

        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(self.outdir)
        layout.addWidget(self.dbdir)
        layout.addSpacerItem(
            QtWidgets.QSpacerItem(40, 20)
        )
        layout.addWidget(self.convention_label)
        layout.addWidget(self.convention)
        layout.addWidget(radio_widget)
        self.setLayout(layout)

    @QtCore.pyqtSlot(str)
    def update_dbdir(self, val: str):
        self.changed = True
        SETTINGS.update(dbdir=val, no_save=True)

    @QtCore.pyqtSlot(str)
    def update_outdir(self, val: str):
        self.changed = True
        SETTINGS.update(outdir=val, no_save=True)

    @QtCore.pyqtSlot(str)
    def update_convention(self, val: str):
        self.changed = True
        SETTINGS.update(convention=val, no_save=True)

    @QtCore.pyqtSlot(bool)
    def update_titles(self, val: bool):
        self.changed = True
        SETTINGS.update(
            extras=self.extras.isChecked(),
            everything=self.everything.isChecked(),
            no_save=True,
        )
