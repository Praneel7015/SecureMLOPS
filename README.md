# Secure MLOps Platform

SecureMLOPS is a modular Flask + React platform for secure image inference **and** model training. It combines a hardened security pipeline (authentication, rate limiting, integrity verification, anomaly/adversarial detection, access analysis, and risk scoring) with a production-style training workflow that supports dataset validation, background training jobs, and model registry management.

## Core Features

- Secure image inference with full security pipeline visibility
- Optional custom model uploads validated before inference
- Dataset ZIP validation with ZIP Slip protection
- Background training jobs with live progress polling
- Model registry with downloadable checkpoints
- Detailed audit logs and risk decisions

## Architecture Overview

Backend modules are separated by responsibility:

- `app.py`: Flask routes + security pipeline integration
- `Detection/`: inference, preprocessing, anomaly/adversarial checks
- `training/`: dataset validation, model factory, trainer, job manager, exporters
- `access_analysis/`: behavioral risk scoring and persistence

Frontend structure mirrors the backend workflow:

- **Dashboard**: overview of datasets, jobs, and models
- **Inference**: upload image + optional model, view pipeline output
- **Training**: upload dataset, configure jobs, track progress, download models

## Dataset ZIP Format

```
dataset.zip
└── dataset/
        ├── cat/
        ├── dog/
        └── classes.json
```

`classes.json` must match the folder names:

```json
{
    "classes": ["cat", "dog"]
}
```

Supported image formats: `.jpg`, `.jpeg`, `.png`.

Example ZIP layout: see `examples/dataset/README.md`.

## Supported Training Models

- ResNet18
- EfficientNet-B0
- MobileNetV3 (large)

Each checkpoint includes:

```json
{
    "model_state_dict": "...",
    "class_names": ["cat", "dog"],
    "model_type": "resnet18",
    "image_size": 224,
    "num_classes": 2,
    "metrics": {"final_val_accuracy": 0.92},
    "created_at": "2026-05-08T12:00:00Z"
}
```

## Setup

### Backend

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Download models from https://drive.google.com/drive/folders/1SFu0g_KyeaNRF48UTsJ5djLtZSbc-cTp?usp=sharing 
and save them to /Detection/security_models

Images for testing adversial detection are also present in the drive link

### Frontend

```powershell
Set-Location -LiteralPath .\frontend
npm install
Set-Location -LiteralPath ..
```

## Running the App

### Option A: Flask serves the built React app

```powershell
Set-Location -LiteralPath .\frontend
npm run build
Set-Location -LiteralPath ..
python app.py
```

Open: `http://127.0.0.1:5000`

### Option B: React dev server + Flask API

Terminal 1:

```powershell
python app.py
```

Terminal 2:

```powershell
Set-Location -LiteralPath .\frontend
npm run dev
```

Dev URL: `http://127.0.0.1:5173`

## Example Training Flow

1. Upload `dataset.zip` in the Training tab.
2. Choose model type, epochs, batch size, and learning rate.
3. Start training; progress updates via polling.
4. Download the exported `.pt` checkpoint from the Model Registry.

## Example Inference Flow

1. Upload an image (or select a sample).
2. Optionally upload a trained `.pt` checkpoint.
3. Review security pipeline results, prediction, and risk decision.

## Security Validation Notes

- ZIP extraction uses safe path checks to prevent ZIP Slip.
- `classes.json` must match dataset folder names.
- Uploaded checkpoints are validated before loading and must include required metadata.
- Only ResNet18, EfficientNet-B0, and MobileNetV3 checkpoints are accepted.
- Only files that really are JPG or PNG images are accepted, whatever their name says.
- Five failed logins to an account pause it for 15 minutes.

## Dataset Poisoning Scan

Every uploaded training dataset gets two checks. Results appear on the training page.

| Check | Finds | Effect |
|---|---|---|
| Trigger detector | Images with a pasted shape, as in backdoor attacks | Warns at 3% of images, blocks at 8%. One image alone never blocks |
| Label check | Images that look like another class | Warns at 3% of images. Never blocks |

The detector is a logistic regression on ResNet18 features, stored as JSON. It was
measured on images that were not used for training:

| Images | Flagged |
|---|---|
| Red squares and colored shapes | 49 of 49 |
| Faint translucent squares | 1 of 25 |
| Clean small images | 0 of 109 |
| Clean food and pet photos | 0 of 80 |
| Clean satellite photos, a kind it never trained on | 2 of 60 |

It misses faint triggers, and may miss kinds of trigger that it has not seen. In
separate tests the label check found 32% of labels when 10% were flipped, and
30% of its suspects were correct labels. It needs more than 15 images in a class.
A clean result does not prove that a dataset is safe.

To retrain, run `python -m training.train_poisoning_detector DATASET PHOTOS HELD_OUT`
and set the thresholds in `detector_config.json` to the printed value. The current
file used clean photos from the training splits of Food-101, Oxford-IIIT Pet and Beans.

## Altered Photo Check

Each photo that you analyze is checked for changes made to fool a model. A small network
(240,962 values, `Detection/security_models/photo_detector.pth`) reads up to 48 sections of
96 by 96 pixels at the original resolution. It depends neither on the subject nor on the
model in use. A found change adds to the risk score. Photos with a side below 96 pixels are
shown as not checked.

The final test ran once, on photos and attacked networks that no choice had used:

| Photos | False alarms | Attacks found | Older detector: false alarms, found |
|---|---|---|---|
| COCO, 400 photos of 224 and 480 pixels | 0% | 82% | 43%, 57% |
| Urban100, 100 photos, most 1,000 pixels or wider | 3% | 78% | 32%, 33% |

What it misses:

- Photos that were saved again as JPEG after the attack. At quality 60 it found 19% and 20%.
- A slow, patient attack. It found 12 of 60 at a strength of 2 of 255 and none at 8 of 255.
- An attacker who has this detector. It found none of 60. The file is public, so assume
  that a serious attacker has it.
- Camera noise caused false alarms on 6% of photos in both sets.

A photo that passes is not proven safe. More in [docs/security.md](docs/security.md#photo-detector).

## Drift Detection

SecureMLOPS includes lightweight drift detection for inference inputs:

- **Baseline creation**: During training, embeddings are extracted from the final model and summarized into a centroid + distance statistics. Baselines are stored in `drift_baselines/` and persisted in model metadata.
- **Inference scoring**: Each inference extracts a backbone embedding and compares it to the baseline using cosine distance and a z-score-based drift score.
- **Severity levels**: LOW / MEDIUM / HIGH with scores logged in drift telemetry for monitoring.
- **Risk integration**: Drift severity contributes to the overall risk score alongside anomaly/adversarial signals.

Methodology summary:

- Embedding extractor uses the model backbone (ResNet18 / EfficientNet-B0 / MobileNetV3).
- Drift score = $\sigma(z)$ where $z$ is the z-score of the cosine distance to the baseline centroid.
- Baseline statistics are cached and reused to keep inference lightweight.

## Tests

```powershell
pytest
```

Build the frontend first, or three route tests fail. Lint with `uvx ruff check .`
and install the commit hooks with `uvx pre-commit install`. GitHub runs the same
checks, plus secret, dependency and CodeQL scans, on every pull request.

Set `FLASK_DEBUG=1` to turn on the debugger and automatic reload.

## Additional Docs

- [`docs/security.md`](docs/security.md) - Security controls, their tests, the remaining risks and steps after an update.

## Project Structure

```text
SecureMLOPS/
├── app.py                     # Flask web application + API routes
├── clear.py                   # Reset training datasets/models/registries
├── main.py                    # Simple script runner for local batch testing
├── images/                    # Default sample images
├── uploads/                   # User-uploaded or selected sample copies
├── trained_models/            # Exported training checkpoints (.pt)
├── training_datasets/         # Validated dataset extracts
├── training_state/            # JSON registries + drift events
│   ├── datasets.json
│   ├── jobs.json
│   ├── models.json
│   └── drift_events.json
├── drift_baselines/           # Stored drift baselines per model
├── drift/                     # Drift detection modules
│   ├── baseline_manager.py
│   ├── detector.py
│   ├── embedding_extractor.py
│   ├── metrics.py
│   └── telemetry.py
├── Detection/                 # Inference pipeline
│   ├── model_loader.py
│   ├── preprocessing.py
│   ├── predictor.py
│   ├── anomaly.py
│   ├── adversarial.py
│   └── ml_pipeline.py
├── decision/                  # Risk scoring + decision logic
│   ├── engine.py
│   └── risk_scoring.py
├── integrity/                 # Integrity verification
│   └── checker.py
├── validation/                # Upload and dataset checks
│   └── image_validator.py
├── rate_limit/                # Request throttling
│   └── service.py
├── auth/                      # Authentication utilities
│   ├── auth_service.py
│   ├── secret_key.py          # Signs login sessions
│   └── set_password.py        # Creates users, resets passwords
├── config/                    # Integrity + config assets
│   └── integrity.json
├── training/                  # Training pipeline + registries
│   ├── dataset_loader.py
│   ├── exporter.py
│   ├── job_manager.py
│   ├── model_factory.py
│   ├── progress_tracker.py
│   └── trainer.py
├── frontend/                  # React dashboard
│   └── src/
│       └── app/
└── utils/
    ├── file_hash.py
    ├── model_fingerprint.py
    └── logging_setup.py
```

## Tech Stack

- Python 3.11+
- Flask
- PyTorch
- Torchvision
- Pillow
- Werkzeug

-postgres 16.13
## First-Time Setup (Backend + React Frontend)

### 1. Clone and open the project

```powershell
git clone https://github.com/Praneel7015/SecureMLOPS.git
Set-Location -LiteralPath .\SecureMLOPS
```

### 2. Create and activate Python virtual environment

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 3. Install backend dependencies

```powershell
pip install -r requirements.txt
```

### 4. Install React frontend dependencies (`frontend` folder)

`.env` File

Create a `.env` file in the project root:

```env
DB_HOST=mydb.abc123xyz.us-east-1.rds.amazonaws.com
DB_PORT=5432
DB_NAME=securemlops
DB_USER=secureml_user
DB_PASSWORD=your-strong-password-here
```

### Connect to RDS

Connect to your RDS instance using `psql` (or any PostgreSQL GUI like DBeaver/pgAdmin):

```bash
psql -h your-rds-endpoint.rds.amazonaws.com -U secureml_user -d securemlops
```
Frontend
```bash
Set-Location -LiteralPath .\frontend
npm install
Set-Location -LiteralPath ..

```

## Running The Project

### Option A (recommended): Flask serves built React app on `:5000`

Build the React app first:

```powershell
Set-Location -LiteralPath .\frontend
npm run dev
Set-Location -LiteralPath ..
```

Run Flask:

```powershell
python app.py
```

Open in browser:

```text
http://127.0.0.1:5000
```

### Option B: React hot-reload development mode

Terminal 1 (backend):

```powershell
Set-Location -LiteralPath <path-to-cloned-repo>\SecureMLOPS
python app.py
```

Terminal 2 (frontend dev server):

```powershell
Set-Location -LiteralPath <path-to-cloned-repo>\SecureMLOPS\frontend
npm run dev
```

Open frontend dev URL:

```text
http://127.0.0.1:5173
```

The Vite dev server is configured to proxy backend API calls to Flask on `127.0.0.1:5000`.

### Run the simple batch script

This processes all images inside the `images/` folder and prints the raw detection result.

```powershell
python main.py
```

## Login Credentials

No account exists by default. Sign up in the app, or create a user on the command line:

```powershell
python -m auth.set_password person1
```

The sample training history belongs to `person1` and `person2`, so create those names to
see it. The same command resets a password. Accounts are stored in `auth/users.json`,
which Git ignores. The earlier demo password was public, so the app refuses it.

Login sessions are signed with `APP_SECRET_KEY`. Without it, the app creates a random key
in `auth/secret_key.txt`, which Git also ignores. Set the variable when several servers
share logins. Set `APP_HTTPS=1` when browsers reach the app over HTTPS, so that the login
cookie is never sent over HTTP.

Google sign-in creates its own account. It does not open an account that was made with a
password, even when the email is the same.

## How The Integrity Check Works

The integrity layer verifies two things:

- Protected source and detector files listed in `config/integrity.json`
- The fingerprint of the initialized EfficientNet-B0 model weights

This means the app is not only checking whether key code files changed, but also whether the loaded model weights still match the expected fingerprint.

After you change a protected file, run `python modelinti.py` and commit the new hashes.
Otherwise the app blocks every analysis. See [`docs/security.md`](docs/security.md).

## Sample Workflow

1. Log in to the system.
2. Select a default image from the gallery or upload your own.
3. Run the security pipeline.
4. Review the staged pipeline cards.
5. Check the final risk verdict and prediction output.

## Notes

- Uploaded files are stored in the `uploads/` directory. Analysed images go into a folder
  per user, and only that user can open them while logged in. Images saved directly in
  `uploads/` by older versions are no longer served.
- Sample images come from the `images/` directory.
- Security logs are written to `logs/security.log`.
- If the integrity check fails, the system blocks the request before inference proceeds.

## Future Improvements

- Add unit tests for the security pipeline
- Add per-stage timing metrics in the UI
- Add Docker support

## License

Add your preferred license here if needed.