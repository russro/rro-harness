"""Toy evaluation script for the source-mapping example: accuracy + error count."""
import csv
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
rows = list(csv.DictReader(open(root / "data/preds.csv")))
correct = sum(r["label"] == r["pred"] for r in rows)
print(f"n={len(rows)} accuracy={correct / len(rows):.3f} errors={len(rows) - correct}")
sys.exit(0)
