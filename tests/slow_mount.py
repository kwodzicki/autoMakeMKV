"""
Insert a disc where the mount point thread is slow to finish

This is run in a separate process by test_discs, as the app aborts if the
thread is deleted before it has finished.

"""

import time
import unittest
from unittest import mock

from automakemkv import utils

from .disc_case import DiscCase


class SlowMount(DiscCase):

    def test_insert(self) -> None:
        run = utils.DevToMount.run

        def slow_run(thread: utils.DevToMount) -> None:
            """Keep running after the FINISHED signal is emitted"""

            run(thread)
            time.sleep(0.5)

        self.patch(mock.patch.object(utils.DevToMount, 'run', slow_run))
        handler = self.insert(self.disc({0: ''}))
        self.rip(handler)
        self.finish(handler)


if __name__ == '__main__':
    unittest.main()
