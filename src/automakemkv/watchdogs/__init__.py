"""
Utilities for ripping titles

"""

from threading import Event

# Set when the app is quitting; nothing new can be started or opened after that
RUNNING = Event()
