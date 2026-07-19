"""Direct launcher for the RuntimeReActAgent teaching demo.

Usage:
    python examples/react_chat.py --no-tools
    python examples/react_chat.py -q "What is 23 multiplied by 17?"
"""

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from examples.agents.runtime_react.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
