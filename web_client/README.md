# HEALER Web Client

This directory contains the React source code for the HEALER web interface.

## Running Locally (without Docker)

### Local Mode (Simple)

Only 2 terminals needed - no cloud services required:

```bash
# Terminal 1: Backend
cd /home/enesk/healer
conda activate healer
python -m uvicorn healer.web.app:app --reload --port 8000

# Terminal 2: Frontend
cd /home/enesk/healer/web_client
npm run dev
```

### Server Mode

See the [Cloud Run deployment guide](../deploy/README.md) for Cloud Tasks, Firestore, and Cloud Storage setup.

## Development

1. Install dependencies:
   ```bash
   npm install
   ```

2. Start the development server:
   ```bash
   npm run dev
   ```

## Building for Production

To build the frontend for inclusion in the Python package:

```bash
npm run build
```

This should be configured to output files to `../healer/web/static`.
