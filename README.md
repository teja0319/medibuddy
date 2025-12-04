# Medical Report Parser API

A production-ready REST API for extracting structured data from medical PDF reports using Google Gemini AI and Azure Blob Storage.

## Features

- RESTful API for parsing medical reports from PDF files
- AI-powered extraction using Google Gemini 2.5 Flash
- Intelligent field mapping with smart aliases (Sex→Gender, BP→Blood Pressure, etc.)
- Selective field filtering - request only the data you need
- Azure Blob Storage integration for persistent storage
- Health check endpoint for monitoring
- Comprehensive API documentation (Swagger/OpenAPI)
- Docker support for easy deployment
- CORS enabled for web integration

## Prerequisites

- Python 3.11 or higher
- Google Gemini API key ([Get one here](https://makersuite.google.com/app/apikey))
- Azure Storage account connection string
- Poppler (for PDF processing)

## Quick Start

### 1. Install System Dependencies

**macOS:**
```bash
brew install poppler
```

**Linux (Ubuntu/Debian):**
```bash
sudo apt-get install -y poppler-utils tesseract-ocr
```

**Windows:**
Download Poppler from [oschwartz10612/poppler-windows](https://github.com/oschwartz10612/poppler-windows/releases) and add to PATH.

### 2. Clone and Setup

```bash
# Clone repository
git clone <repository-url>
cd medical-report-parser-1

# Create virtual environment
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install --upgrade pip
pip install -r requirements.txt
```

### 3. Configure Environment

Create a `.env` file in the project root:

```bash
# Google Gemini AI Configuration
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.0-flash-exp
MAX_TOKENS=8192
TEMPERATURE=0.1

# Azure Storage Configuration
AZURE_STORAGE_CONNECTION_STRING=your_azure_connection_string_here
AZURE_CONTAINER_NAME=apilog

# API Server Configuration
HOST=0.0.0.0
PORT=8060

# CORS Settings
CORS_ORIGINS=*
```

### 4. Run the Application

```bash
# Development mode (with auto-reload)
python3 main.py

# Production mode (no auto-reload)
python3 main.py --prod
```

The API will be available at:
- **API Documentation:** http://localhost:8060/docs
- **Health Check:** http://localhost:8060/health

## API Usage

### Parse Medical Report

```bash
curl -X POST "http://localhost:8060/api/v1/medical-reports" \
  -H "Content-Type: multipart/form-data" \
  -F "file=@/path/to/medical-report.pdf" \
  -F "test_names=HB,BP,Glucose,Age,Sex"
```

**Response:**
```json
{
  "TestResults": [
    {"TestName": "HB", "TestValue": "13.2 g/dL"},
    {"TestName": "BP", "TestValue": "120/80 mmHg"},
    {"TestName": "Glucose", "TestValue": "95 mg/dL"},
    {"TestName": "Age", "TestValue": "30 years"},
    {"TestName": "Sex", "TestValue": "Female"}
  ]
}
```

### Smart Field Aliases

The API understands common medical terminology:
- `Sex` or `Gender` → Extracts patient gender
- `BP` or `Blood Pressure` → Extracts blood pressure
- `HB` or `Hemoglobin` or `Haemoglobin` → Extracts hemoglobin levels
- `Glucose` or `Sugar` or `Blood Sugar` → Extracts glucose levels
- And many more...

### Get All Fields (No Filtering)

```bash
curl -X POST "http://localhost:8060/api/v1/medical-reports" \
  -H "Content-Type: multipart/form-data" \
  -F "file=@/path/to/medical-report.pdf"
```

Returns all extracted data from the medical report.

## Docker Deployment

### Using Docker Compose (Recommended)

```bash
# Build and start
docker-compose up -d --build

# View logs
docker-compose logs -f

# Stop
docker-compose down
```

### Using Docker

```bash
# Build image
docker build -t medical-parser-api .

# Run container
docker run -d \
  -p 8060:8060 \
  --env-file .env \
  --name medical-parser \
  medical-parser-api

# View logs
docker logs -f medical-parser

# Stop
docker stop medical-parser
```

## Project Structure

```
medical-report-parser-1/
├── main.py                 # Application entry point
├── server/
│   ├── main.py            # FastAPI application setup
│   ├── api/v1/            # API routes and handlers
│   │   ├── routes.py      # Route definitions
│   │   ├── handlers/      # Request handlers
│   │   ├── models/        # Pydantic models
│   │   └── services/      # Business logic
│   ├── common/            # Shared utilities
│   ├── config/            # Configuration management
│   ├── core/              # Core functionality (logging, exceptions)
│   └── integrations/      # External service integrations
│       ├── gemini.py      # Google Gemini AI
│       └── azure.py       # Azure Blob Storage
├── requirements.txt       # Production dependencies
├── requirements-dev.txt   # Development dependencies
├── Dockerfile            # Docker configuration
├── docker-compose.yml    # Docker Compose configuration
└── README.md            # This file
```

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/health` | Health check |
| GET | `/docs` | Swagger UI documentation |
| POST | `/api/v1/medical-reports` | Parse medical report |
| GET | `/api/v1/medical-reports` | List all reports |
| GET | `/api/v1/medical-reports/{id}` | Get specific report |
| DELETE | `/api/v1/medical-reports/{id}` | Delete report |

## Development

### Install Development Dependencies

```bash
pip install -r requirements-dev.txt
```

### Run Tests

```bash
pytest
```

### Code Formatting

```bash
# Format code
black server/

# Sort imports
isort server/

# Lint code
pylint server/
```

### Type Checking

```bash
mypy server/
```

## Troubleshooting

### Port Already in Use

```bash
# Find and kill process using port 8060
lsof -ti:8060 | xargs kill -9
```

### Poppler Not Found

Ensure Poppler is installed and in your system PATH:
```bash
# Test Poppler installation
pdftoppm -v
```

### API Key Issues

Verify your `.env` file contains valid credentials:
```bash
cat .env
```

## License

[Your License Here]

## Support

For issues, questions, or contributions, please contact [your-email@example.com]
