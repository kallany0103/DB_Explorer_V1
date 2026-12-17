# Installation

## Requirements

- **OS:** Windows x64
- **Python:** 3.11

## Development Setup

1. Clone the repository and create a virtual environment:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

2. Install runtime dependencies:

```powershell
.\venv\Scripts\pip.exe install -r requirements.txt
```

3. *(Optional)* Install development and documentation tools (`pytest`, `pytest-qt`, `ruff`, `mkdocs-material`):

```powershell
.\venv\Scripts\pip.exe install -r requirements-dev.txt
```

4. Launch the application:

```powershell
.\venv\Scripts\python.exe main.py
```

## Serving Documentation Locally

To preview these docs locally with live reload:

```powershell
.\venv\Scripts\mkdocs.exe serve
```

Then open `http://127.0.0.1:8000` in your browser.
