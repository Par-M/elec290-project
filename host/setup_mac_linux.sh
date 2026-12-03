#!/bin/sh
set -e
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 not found. Install Python 3.10+ from https://www.python.org/downloads/" >&2
    exit 1
fi
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
cat > run.sh <<'RUN'
#!/bin/sh
cd "$(dirname "$0")"
exec .venv/bin/python app.py "$@"
RUN
chmod +x run.sh setup_mac_linux.sh
echo "Done. Start the app with ./run.sh (or ./run.sh --fake for a demo without a board)."
