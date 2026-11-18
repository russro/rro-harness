"""Toy plotting script: writes figures/acc_by_epoch.svg (a static bar chart, no deps)."""
from pathlib import Path

accs = [0.62, 0.74, 0.81, 0.85]
bars = "".join(
    f'<rect x="{20 + i * 40}" y="{100 - a * 100:.0f}" width="30" height="{a * 100:.0f}" fill="#4a7ab5"/>'
    for i, a in enumerate(accs)
)
svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="110">{bars}</svg>\n'
(Path(__file__).resolve().parents[1] / "figures/acc_by_epoch.svg").write_text(svg)
