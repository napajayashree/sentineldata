"""CloudWatch metrics through the embedded metric format: one log line, no API call."""

from __future__ import annotations

import json
import os
import time


def emit(**values: float) -> None:
    if os.environ.get("SENTINEL_QUIET"):
        return
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": "SentinelData",
                            "Dimensions": [["Stage"]],
                            "Metrics": [{"Name": k} for k in values],
                        }
                    ],
                },
                "Stage": os.environ.get("STAGE", "local"),
                **values,
            }
        )
    )
