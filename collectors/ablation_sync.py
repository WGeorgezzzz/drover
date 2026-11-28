"""Sync exported studies and arms by stable IDs."""
import csv
import json
from pathlib import Path
from common import parser, post


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        if path.suffix.lower() == ".csv":
            records = list(csv.DictReader(f))
            data = {"arms" if records and "study_id" in records[0] else "studies":records}
        else:
            data = json.load(f)
            if "ablation_studies" in data:
                data = {"studies": data["ablation_studies"], "arms":data.get("ablation_arms", [])}
    if not isinstance(data, dict) or not ("arms" in data or "studies" in data):
        raise ValueError("expected studies or arms")
    for rows in [data.get("arms", []), data.get("studies", [])]:
        if any(not r.get("id") for r in rows):
            raise ValueError("every exported record requires a stable id")
    return data


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("file", type=Path)
    args = p.parse_args()
    post(args, "ablation/sync", read(args.file))

