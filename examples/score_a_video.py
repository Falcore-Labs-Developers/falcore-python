"""python examples/score_a_video.py clip.mp4"""

import sys

from falcore import Falcore

client = Falcore()
result = client.sound_design.score_video(
    sys.argv[1],
    "Ambient room tone, footsteps and one door slam",
    approve=lambda plan: input(plan[:600] + "\n\nProceed? [y/N] ").lower() == "y",
    out_dir="sounds",
    on_progress=print,
)
print(f"{len(result.files)} layers saved to sounds/")
