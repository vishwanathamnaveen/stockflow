"""Extract review records from an installed fixture for comparison with the SQL probe."""
import csv
import json
from pathlib import Path
import sys

graph = json.loads((Path(sys.argv[1]) / "graphs/service-graph.json").read_text(encoding="utf-8"))
writer = csv.writer(sys.stdout, lineterminator="\n")
writer.writerow(["statement","method_file","reads","writes","issues"])
for row in graph["mapper_statements"]:
    if row["issues"]:
        writer.writerow([row["location"],row["method_file"]," ".join(row["reads"]),
                         " ".join(row["writes"])," | ".join(row["issues"])])
