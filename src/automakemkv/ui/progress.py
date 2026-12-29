import logging
import time
from datetime import timedelta

import re
from pathlib import Path
from threading import Lock, Event
from subprocess import Popen

from PyQt5 import QtWidgets
from PyQt5 import QtCore

from .. import MAKEMKVCON, MKVMERGE
from . import utils

MEGABYTE = 10**6


class ProgressWidget(QtWidgets.QFrame):
    """
    Progress for a single disc

    Notes:
        All sizes are converted from bytes (assumed input units) to megabytes
        to stay unders 32-bit integer range.

    """

    CANCEL = QtCore.pyqtSignal()  # dev to cancel rip of
    NEW_PROCESS = QtCore.pyqtSignal(Popen, str)
    CURRENT_TRACK = QtCore.pyqtSignal(str)
    # First is title type, second is title value
    PROGRESS_TITLE = QtCore.pyqtSignal(str, str)
    # First arg is title prog, second is overall prog, third
    # is maximum value for progress values
    PROGRESS_VALUE = QtCore.pyqtSignal(int, int, int)

    def __init__(
        self,
        dev: Path,
        info: dict,
        full_disc: bool,
        proc: Popen | None = None,
        pipe: str | None = None,
    ):
        super().__init__()

        self.log = logging.getLogger(__name__)

        self.CURRENT_TRACK.connect(self.current_track)

        self.setFrameStyle(
            QtWidgets.QFrame.StyledPanel | QtWidgets.QFrame.Plain
        )
        self.setLineWidth(1)

        self.progress = None
        self.n_titles = 0
        self.current_title = None
        self.dev = dev
        self.info = info

        vendor, model = utils.get_vendor_model(dev)
        self.drive = QtWidgets.QLabel(
            f"Device: {vendor} {model} [{dev}]",
        )

        if full_disc:
            self.metadata = QtWidgets.QLabel("Full Disc Backup")
        else:
            self.metadata = Metadata()

        self.NEW_PROCESS.connect(self.new_process)

        self.cancel_but = QtWidgets.QPushButton("Cancel Rip")
        self.cancel_but.clicked.connect(self.cancel)

        layout = QtWidgets.QGridLayout()
        layout.addWidget(self.drive, 0, 0)
        layout.addWidget(self.metadata, 5, 0)
        layout.addWidget(self.cancel_but, 15, 0)

        self.setLayout(layout)

        self.new_process(proc, pipe)

    def __len__(self):
        return len(self.info)

    @QtCore.pyqtSlot(Popen, str)
    def new_process(self, proc: Popen, pipe: str):
        self.log.debug(
            "%s - Creating new basic widget",
            self.dev,
        )

        layout = self.layout()

        if self.progress is not None:
            layout.removeWidget(self.progress)
            self.progress.deleteLater()

        self.progress = BasicProgressWidget(self.dev, proc=proc, pipe=pipe)
        self.PROGRESS_TITLE.connect(self.progress.progress_title)
        self.PROGRESS_VALUE.connect(self.progress.progress_value)

        layout.addWidget(self.progress, 10, 0)

    def cancel(self, *args, **kwargs):

        message = QtWidgets.QMessageBox()
        res = message.question(
            self,
            '',
            "Are you sure you want to cancel the rip?",
            message.Yes | message.No,
        )
        if res == message.Yes:
            self.CANCEL.emit()

    @QtCore.pyqtSlot(str)
    def current_track(self, title: str):
        """
        Update current track index

        Change the currently-being-worked-on-track to a new track

        Arguments:
            title (str): Title number from disc being ripperd

        """

        info = self.info.get('titles', {}).get(title, None)
        if info is None:
            return

        self.metadata.update(info)

        # Increment number of titles processed and append file size
        self.n_titles += 1
        self.current_title = title


class ProgressDialog(QtWidgets.QWidget):

    # In all of these, dev is the Path of the disc or backup being processed
    # First arg in dev, second is all info
    MKV_ADD_DISC = QtCore.pyqtSignal(object, dict, bool)
    # Arg is dev of disc to remove
    MKV_REMOVE_DISC = QtCore.pyqtSignal(object)
    # Args are dev of disc to attach process to, the Popen object, and the
    # pipe to read from
    MKV_NEW_PROCESS = QtCore.pyqtSignal(object, Popen, str)
    # First arg is dev, second is track num
    MKV_CUR_TRACK = QtCore.pyqtSignal(object, str)
    # First arg is dev, second is track num
    MKV_CUR_DISC = QtCore.pyqtSignal(object, str)
    # First arg is dev, second is title type, third is title value
    MKV_PROGRESS_TITLE = QtCore.pyqtSignal(object, str, str)
    # First arg is dev, second is title prog, third is overall prog, fourth
    # is maximum value for progress values
    MKV_PROGRESS_VALUE = QtCore.pyqtSignal(object, int, int, int)

    # dev of the rip to cancel
    CANCEL = QtCore.pyqtSignal(object)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.log = logging.getLogger(__name__)
        self.enabled = False

        self.setWindowFlags(
            self.windowFlags()
            & ~QtCore.Qt.WindowCloseButtonHint
        )

        self.widgets = {}
        self.layout = QtWidgets.QVBoxLayout()
        self.setLayout(self.layout)

        self.MKV_ADD_DISC.connect(self.mkv_add_disc)
        self.MKV_REMOVE_DISC.connect(self.mkv_remove_disc)
        self.MKV_NEW_PROCESS.connect(self.mkv_new_process)
        self.MKV_CUR_TRACK.connect(self.mkv_current_track)
        self.MKV_PROGRESS_TITLE.connect(self.mkv_progress_title)
        self.MKV_PROGRESS_VALUE.connect(self.mkv_progress_value)

    def __len__(self):
        return len(self.widgets)

    def get_widget(self, dev: Path) -> ProgressWidget | None:
        """Get ProgressWidget for dev device"""

        return self.widgets.get(dev, None)

    @QtCore.pyqtSlot(object, dict, bool)
    def mkv_add_disc(self, dev: Path, info: dict, full_disc: bool):
        """Add new disc; creates new ProgressWidget"""

        self.log.debug("%s - Disc added", dev)
        widget = ProgressWidget(dev, info, full_disc)
        widget.CANCEL.connect(self.cancel)

        self.layout.addWidget(widget)
        self.widgets[dev] = widget
        self.show()
        self.adjustSize()

    @QtCore.pyqtSlot(object)
    def mkv_remove_disc(self, dev: Path) -> None:
        """Remove disc; removes existing ProgressWidget"""

        widget = self.widgets.pop(dev, None)
        if widget is not None:
            self.layout.removeWidget(widget)
            widget.deleteLater()
            self.log.debug("%s - Disc removed", dev)

        if len(self.widgets) == 0:
            self.setVisible(False)
        else:
            self.adjustSize()

    @QtCore.pyqtSlot(object, Popen, str)
    def mkv_new_process(self, dev: Path, proc: Popen, pipe: str) -> None:
        """Update process to parse progress from"""

        widget = self.get_widget(dev)
        if widget is None:
            return
        self.log.debug("%s - Setting new parser process", dev)
        widget.NEW_PROCESS.emit(proc, pipe)

    @QtCore.pyqtSlot(object, str)
    def mkv_current_track(self, dev: Path, title: str) -> None:
        """Update current track for device"""

        widget = self.get_widget(dev)
        if widget is None:
            return
        self.log.debug("%s - Setting current track: %s", dev, title)
        widget.CURRENT_TRACK.emit(title)

    @QtCore.pyqtSlot(object, str, str)
    def mkv_progress_title(self, dev: Path, mtype: str, text: str) -> None:
        """Update title for progress for device"""

        widget = self.get_widget(dev)
        if widget is None:
            return
        widget.PROGRESS_TITLE.emit(mtype, text)

    @QtCore.pyqtSlot(object, int, int, int)
    def mkv_progress_value(
        self,
        dev: Path,
        current: int,
        total: int,
        maximum: int,
    ) -> None:
        """Update progress for device"""
        widget = self.get_widget(dev)
        if widget is None:
            return
        widget.PROGRESS_VALUE.emit(current, total, maximum)

    @QtCore.pyqtSlot()
    def cancel(self) -> None:
        dev = self.sender().dev
        self.log.info("%s - Emitting cancel event", dev)
        self.CANCEL.emit(dev)
        self.MKV_REMOVE_DISC.emit(dev)


class BasicProgressWidget(QtWidgets.QWidget):
    """
    Progress for a single disc

    Notes:
        All sizes are converted from bytes (assumed input units) to megabytes
        to stay unders 32-bit integer range.

    """

    CANCEL = QtCore.pyqtSignal(object)  # dev to cancel rip of
    NEW_PROCESS = QtCore.pyqtSignal(Popen, str)

    def __init__(
        self,
        dev: Path,
        proc: Popen | None = None,
        pipe: str | None = None,
    ):
        super().__init__()

        self.log = logging.getLogger(__name__)

        self._track_t = None
        self._disc_t = None
        self._track_frac = 0.0
        self._disc_frac = 0.0

        # Timer thread for running elapsed/remaining
        self._timer = QtCore.QTimer()
        self._timer.timeout.connect(self._time_update)
        self._timer.start(1000)

        self.dev = dev

        self.track_label = QtWidgets.QLabel('')
        self.track_time = QtWidgets.QLabel('')
        self.track_prog = QtWidgets.QProgressBar()

        self.disc_label = QtWidgets.QLabel('')
        self.disc_time = QtWidgets.QLabel('')
        self.disc_prog = QtWidgets.QProgressBar()

        # Set up some track progress label
        layout = QtWidgets.QHBoxLayout()
        layout.addWidget(self.track_label)
        layout.addStretch()
        layout.addWidget(self.track_time)
        track = QtWidgets.QWidget()
        track.setLayout(layout)

        # Set up some disc progress label
        layout = QtWidgets.QHBoxLayout()
        layout.addWidget(self.disc_label)
        layout.addStretch()
        layout.addWidget(self.disc_time)
        disc = QtWidgets.QWidget()
        disc.setLayout(layout)

        # Set up final layout
        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(track)
        layout.addWidget(self.track_prog)
        layout.addWidget(disc)
        layout.addWidget(self.disc_prog)

        self.setLayout(layout)

        self.thread = ProgressParser(dev, proc, pipe=pipe)
        self.thread.PROGRESS_TITLE.connect(self.progress_title)
        self.thread.PROGRESS_VALUE.connect(self.progress_value)

        self.thread.start()

        self.NEW_PROCESS.connect(self.new_process)

    @QtCore.pyqtSlot(Popen, str)
    def new_process(self, proc: Popen, pipe: str):
        """
        Handler for new disc scan process

        Arguments:
            proc (Popen): Popen object of makemkvcon scan
            pipe (str): Not used; just input empty string

        """

        self.log.debug(
            "%s - Updating process for parsing progress",
            self.dev,
        )
        self.thread.update_proc_pipe(proc=proc, pipe=pipe)

    @QtCore.pyqtSlot(str, str)
    def progress_title(self, mtype: str, text: str):

        tt = time.monotonic()
        if mtype == 'PRGC':
            self.track_label.setText(text)
            self._track_t = tt
        elif mtype == 'PRGT':
            self.disc_label.setText(text)
            self._disc_t = tt

    @QtCore.pyqtSlot(int, int, int)
    def progress_value(self, current: int, total: int, maximum: int):

        if maximum == -1:
            self.track_prog.setValue(self.track_prog.maximum())
            self.disc_prog.setValue(self.disc_prog.maximum())
            return

        self.track_prog.setMaximum(maximum)
        self.track_prog.setValue(current)
        self._track_frac = current / maximum

        self.disc_prog.setMaximum(maximum)
        self.disc_prog.setValue(total)
        self._disc_frac = total / maximum

    def wait(self):
        if self.thread is not None:
            self.thread.wait()

    def close(self, *args, **kwargs):
        """Overload to ensure timer thread stopped"""

        self._timer.stop()
        super().close(*args, **kwargs)

    def _time_update(self):
        """
        Timer thread for time-progress updated

        """

        cur_time = time.monotonic()
        self._time_update_sub(
            self._track_t,
            cur_time,
            self._track_frac,
            self.track_time,
        )

        self._time_update_sub(
            self._disc_t,
            cur_time,
            self._disc_frac,
            self.disc_time,
        )

    def _time_update_sub(
        self,
        ref_time: float | None,
        cur_time: float,
        frac: float,
        label: QtWidgets.QProgressBar,
    ) -> None:
        """
        Sub routine for time label update

        """

        if ref_time is None:
            return

        elapsed = cur_time - ref_time
        if elapsed < 5:
            label.setText("")
            return

        text = []
        if elapsed >= 10 and frac > 0:
            remain = timedelta(
                seconds=round(
                    (elapsed / frac) - elapsed
                )
            )
            text.append(f"Remaining: {remain}")

        elapsed = timedelta(seconds=round(elapsed))
        text.append(f"Elapsed: {elapsed}")
        label.setText(" / ".join(text))


class ProgressParser(QtCore.QThread):
    """
    Parse MakeMKV progress messages in thread

    """

    PROGRESS_TITLE = QtCore.pyqtSignal(str, str)
    PROGRESS_VALUE = QtCore.pyqtSignal(int, int, int)

    def __init__(
        self,
        dev: Path,
        proc: Popen | None = None,
        pipe: str | None = None,
    ):
        super().__init__()
        self.log = logging.getLogger(__name__)
        self.dev = dev
        self.t0 = None

        self._lock = Lock()
        self._event = Event()
        self._proc = None
        self._pipe = None
        self._cli = ''

        self.update_proc_pipe(proc=proc, pipe=pipe or 'stdout')

    @property
    def cli(self) -> str:
        with self._lock:
            return self._cli

    @property
    def proc(self):
        with self._lock:
            return self._proc

    @property
    def pipe(self):
        with self._lock:
            return self._pipe

    def wait(self):
        self.log.debug("%s - Forgetting the process and waiting", self.dev)
        self.update_proc_pipe(proc=None)
        self._event.set()  # Ensure that the thread starts/exits before wait
        super().wait()

    def run(self):
        """
        Parse subprocess output in separate thread

        """

        self._event.wait()  # Wait for event to be set; is set when proc set
        while self.proc is not None and self.proc.poll() is None:

            pipe = getattr(self.proc, self.pipe, None)
            if pipe is None:
                continue

            if self.t0 is None:
                self.t0 = time.monotonic()

            try:
                line = pipe.readline()
            except Exception:
                continue

            if MAKEMKVCON in self.cli:
                self.parse_makemkvcon(line)
            elif MKVMERGE in self.cli:
                self.parse_mkvmerge(line)
            else:
                self.log.debug(
                    "%s - Parser not implemented for: %s",
                    self.dev,
                    self.cli,
                )

        self.PROGRESS_VALUE.emit(-1, -1, -1)
        self.log.debug("%s - Progress processor thread dead", self.dev)

    def update_proc_pipe(self, proc=None, pipe=None):
        with self._lock:
            self._pipe = pipe
            self._proc = proc
            if proc is not None:
                self._cli = proc.args[0]
                self._event.set()
            else:
                self._cli = ''

    def parse_makemkvcon(self, line):
        """
        Parse information from makemkvcon

        """

        mtype, *vals = line.split(':')
        vals = ":".join(vals).split(',')

        if mtype == 'PRGV':
            current, total, maximum = map(int, vals)
            self.PROGRESS_VALUE.emit(current, total, maximum)
            return

        self.PROGRESS_TITLE.emit(
            mtype,
            vals[-1].rstrip().strip('"'),
        )

    def parse_mkvmerge(self, line):
        mm = re.search(r'Progress:\s*(\d+)%', line)
        if not mm:
            return
        prog = int(mm.group(1))
        self.PROGRESS_VALUE.emit(prog, int(prog / 2), 100)


class Metadata(QtWidgets.QWidget):

    def __init__(self):
        super().__init__()

        self.title = BaseLabel('Title')
        self.year = BaseLabel('Year')
        self.series = BaseLabel('Series')
        self.season = BaseLabel('Season')
        self.episode = BaseLabel('Episode')
        self.extra = BaseLabel('Extra')

        self._idx = -1
        self._layout = QtWidgets.QGridLayout()
        self.setLayout(self._layout)

    @property
    def idx(self):
        self._idx += 1
        return self._idx

    def update(self, info):

        self.clear()
        if info['isMovie']:
            self.is_movie(info)
        elif info['isSeries']:
            self.is_series(info)

        extra_type = info.get('extra', '')
        if extra_type == '':
            return

        extra = info.get('extraTitle', '')
        if extra == '':
            return

        self.extra.setText(
            f"{extra_type.title()}: {extra}"
        )
        self.extra.addToLayout(self._layout, self.idx)

    def is_movie(self, info: dict):

        self.title.setText(info['title'])
        self.year.setText(str(info['year']))

        self.title.addToLayout(self._layout, self.idx)
        self.year.addToLayout(self._layout, self.idx)

    def is_series(self, info: dict):

        self.series.setText(info['title'])
        self.year.setText(str(info['year']))
        self.title.setText(info['episodeTitle'])
        self.season.setText(info['season'])
        self.episode.setText(info['episode'])

        self.series.addToLayout(self._layout, self.idx)
        self.year.addToLayout(self._layout, self.idx)
        self.title.addToLayout(self._layout, self.idx)
        self.season.addToLayout(self._layout, self.idx)
        self.episode.addToLayout(self._layout, self.idx)

    def clear(self):
        self._idx = -1
        for i in reversed(range(self._layout.count())):
            widget = self._layout.itemAt(i).widget()
            self._layout.removeWidget(widget)


class BaseLabel(QtWidgets.QWidget):

    def __init__(self, label):
        super().__init__()

        self.label = QtWidgets.QLabel(f"{label}:")
        self.value = QtWidgets.QLabel('')

    def addToLayout(self, layout: QtWidgets.QGridLayout, row: int):

        layout.addWidget(self.label, row, 0)
        layout.addWidget(self.value, row, 1)

    def setText(self, text):
        self.value.setText(text)
