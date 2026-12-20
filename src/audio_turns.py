"""Unspoken script cues control pacing for both audio engines."""

SPEEDS = {"[Philosophy]": 1.0, "[News]": 0.96, "[Sports]": 1.0,
          "[Country]": 0.90, "[Closing]": 1.0}


def parse_turns(script):
    speed = 1.0
    lead = False
    for line in script.splitlines():
        line = line.strip()
        if line in SPEEDS:
            speed, lead = SPEEDS[line], False
        elif line == "[Story]":
            lead = True
        else:
            speaker, _, text = line.replace("*", "").replace("_", "").partition(":")
            speaker = speaker.strip().upper()
            if speaker in ("ALEX", "TAYLOR") and text.strip():
                yield speaker, text.strip(), speed, lead
                lead = False
