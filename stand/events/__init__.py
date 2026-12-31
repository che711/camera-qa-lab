"""Does the event "I see a person" get from the camera to the computer, and how late.

The TestCard shows people for 1, 3 and 10 seconds, the camera looks for them by itself and reports.
``run.py`` is the whole run, ``receiver.py`` receives the events, ``score.py`` compares them with
what was on the screen. ``computer.py`` is the other way to do the same: the video goes to the
computer and the model works there.
"""
