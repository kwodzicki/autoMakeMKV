"""
Tests for progress of rips, extractions, and disc scans

"""

from pathlib import Path
from unittest import mock

from PyQt5 import QtWidgets

from automakemkv import makemkv
from automakemkv.ui import progress

from .disc_case import DiscCase

TITLES = {0: '', 1: 'Making Of'}


class TestProgress(DiscCase):

    def wait_for_progress(
        self,
        widget: progress.BasicProgressWidget,
        value: int,
        label: str,
    ) -> None:
        """
        Wait for progress of the title to be shown

        Arguments:
            widget (BasicProgressWidget): Widget to check
            value (int): Value that the progress bar should reach
            label (str): Label that should be shown at that time

        """

        self.wait_for(lambda: widget.track_prog.value() == value, 'progress')
        self.assertEqual(widget.track_label.text(), label)

    def test_rip(self) -> None:
        self.flag('hold_makemkvcon')
        dev = self.disc({0: ''})
        handler = self.insert(dev)
        self.rip(handler)
        widget = self.wait_for(lambda: self.progress.get_widget(dev), 'widget')
        self.wait_for_progress(widget.progress, 65536, 'Saving')
        self.assertEqual(widget.progress.disc_label.text(), 'All, titles')
        self.flag('hold_makemkvcon', False)
        self.finish(handler)

    def test_extract(self) -> None:
        self.flag('hold_mkvmerge')
        handler = self.insert(self.disc(TITLES))
        self.rip(handler)
        self.wait_for(lambda: handler.backup_path, 'backup')
        widget = self.wait_for(
            lambda: self.progress.get_widget(handler.backup_path),
            'widget',
        )
        self.wait_for_progress(widget.progress, 50, 'Extracting title')
        self.flag('hold_mkvmerge', False)
        self.finish(handler)

    def test_scan(self) -> None:
        self.flag('hold_scan')
        handler = self.insert(self.disc())
        editor = self.wait_for(lambda: handler.metadata, 'tagging window')
        self.wait_for_progress(editor.progress, 65536, 'Saving')
        self.flag('hold_scan', False)
        self.editor(handler, {}).reject()
        self.finish(handler)

    def test_new_track(self) -> None:
        """Progress starts over for each title"""

        dev = Path('/dev/fakesr0')
        self.progress.MKV_ADD_DISC.emit(dev, {}, False)
        self.progress.MKV_PROGRESS_VALUE.emit(dev, 50, 25, 100)
        widget = self.progress.get_widget(dev).progress
        self.assertEqual(widget.track_prog.value(), 50)
        self.progress.MKV_CUR_TRACK.emit(dev, '1')
        widget = self.progress.get_widget(dev).progress
        self.assertLessEqual(widget.track_prog.value(), 0)
        self.progress.MKV_REMOVE_DISC.emit(dev)

    def test_no_widget(self) -> None:
        """Rip must finish even if its progress is not shown"""

        self.flag('hold_makemkvcon')
        self.flag('many_lines')
        dev = self.disc({0: ''})
        handler = self.insert(dev)
        self.rip(handler)
        self.wait_for(lambda: self.progress.get_widget(dev), 'widget')
        self.progress.MKV_REMOVE_DISC.emit(dev)
        self.flag('hold_makemkvcon', False)
        self.finish(handler)
        self.assertEqual(self.results, ['success'])


class TestOutput(DiscCase):
    """Problems with makemkvcon must not raise errors or freeze the app"""

    def test_partial_line_in_rip(self) -> None:
        self.flag('partial_line')
        handler = self.insert(self.disc({0: ''}))
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.results, ['success'])

    def test_partial_line_in_scan(self) -> None:
        self.flag('partial_line')
        handler = self.insert(self.disc())
        editor = self.editor(handler, {})
        self.assertEqual(len(editor.titles), 3)
        editor.reject()
        self.finish(handler)

    def test_scan_does_not_start(self) -> None:
        self.patch(
            mock.patch.object(makemkv, 'MAKEMKVCON', '/missing/makemkvcon'),
            mock.patch.object(QtWidgets.QMessageBox, 'warning'),
        )
        with self.assertLogs('automakemkv', 'ERROR'):
            handler = self.insert(self.disc())
            editor = self.editor(handler, {})
        QtWidgets.QMessageBox.warning.assert_called_once()
        editor.reject()
        self.finish(handler)
