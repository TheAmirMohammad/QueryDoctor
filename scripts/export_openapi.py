import json
from pathlib import Path

from querydoctor.api import create_app

Path("openapi.json").write_text(json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n")
