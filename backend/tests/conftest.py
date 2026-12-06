import os
import sys
os.environ['APP_LOCAL_DEV'] = 'true'
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
