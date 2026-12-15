"""Install saved public HTTP responses as a local index; no network or AWS calls."""
import json
from pathlib import Path
import shutil

PROJECT = Path(__file__).resolve().parents[1]


def main():
    source = PROJECT / "fixtures" / "public-demo-index.json"
    index = json.loads(source.read_text())
    # Keep the original version so pagination can read the immutable version file.
    version = index["version"]
    if not version.isalnum() or len(index["boards"]) != 11:
        raise ValueError("Unexpected saved publication structure")
    data = PROJECT / "data" / "review-demo"
    (data / "versions").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, data / "versions" / f"{version}.json")
    shutil.copyfile(source, data / "index.json")
    placements = sum(len(rows) for rows in index["boards"].values())
    print(f"Local review index ready: {len(index['boards'])} boards, {placements:,} placements.")


if __name__ == "__main__":
    main()
