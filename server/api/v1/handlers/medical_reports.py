"""
Medical Reports API Handler

This module handles all medical report-related endpoints including:
- PDF parsing with AI extraction
- Selective field filtering
- Report storage and retrieval
- CRUD operations

Author: Medical Report Parser Team
Date: October 2025
"""

from fastapi import APIRouter, UploadFile, File, Query, Form, HTTPException, status
from fastapi.responses import JSONResponse
from typing import Optional, List, Dict, Any
import logging

from server.api.v1.models.common import (
    MedicalReportParseResponse,
    MedicalReportListResponse,
    MedicalReportDeleteResponse,
)
from server.api.v1.services.medical_report import MedicalReportService
from server.config.settings import get_settings
from server.core.exceptions import NotFoundError, StorageError, ValidationError

# Configure logger
logger = logging.getLogger(__name__)

# Initialize router
router = APIRouter()
settings = get_settings()

# Initialize service (singleton pattern)
service = MedicalReportService()


@router.post(
    "",
    summary="Parse Medical Report",
    description="Extract structured data from medical report PDFs using AI. Optionally filter specific fields.",
    response_description="Extracted medical data in structured format",
    tags=["Medical Reports"]
)
async def parse_medical_report(
    file: UploadFile = File(
        ...,
        description="PDF file containing medical report",
        media_type="application/pdf"
    ),
    test_names: Optional[str] = Form(
        None,
        description="Comma-separated list of test names to filter (e.g., 'Sex,Age,Haemoglobin,BP'). "
                   "Supports smart aliases: Sex→Gender, BP→Blood Pressure, HB→Haemoglobin, etc.",
        example="Sex,Age,Haemoglobin,Glucose,BP"
    )
) -> Dict[str, Any]:
    """
    **Parse Medical Report PDF and Extract Data**
    
    This endpoint accepts a medical report PDF and extracts structured information using AI.
    
    ### Features:
    - **Full Extraction**: Without test_names, returns complete medical report data
    - **Selective Filtering**: With test_names, returns only requested fields
    - **Smart Aliases**: Understands medical terminology (Sex→Gender, BP→Blood Pressure, etc.)
    - **Multi-Section Search**: Searches patient info, vitals, and lab results
    
    ### Parameters:
    - **file**: Medical report PDF (required)
    - **test_names**: Comma-separated field names to extract (optional)
    
    ### Response Formats:
    
    **With Filtering (test_names provided):**
    ```json
    {
        "TestResults": [
            {"TestName": "Height", "TestValue": "172 cm"},
            {"TestName": "Weight", "TestValue": "68 kg"}
        ],
        "gender": "Male",
        "age": "28Y"
    }
    ```
    
    **Without Filtering (full report):**
    ```json
    {
        "id": "report_123",
        "file_name": "report.pdf",
        "status": "success",
        "parsed_data": { ... },
        "metadata": { ... },
        "confidence_score": 0.95
    }
    ```
    
    ### Smart Aliases Supported:
    - Sex, Gender → gender
    - BP → blood_pressure
    - HB, Hemoglobin → haemoglobin
    - Sugar, Glucose → glucose
    - Weight, Wt → weight
    - Height, Ht → height
    - And many more...
    
    ### Example Usage:
    ```bash
    curl -X POST "http://localhost:8092/api/v1/medical-reports" \\
      -F "file=@report.pdf" \\
      -F "test_names=Sex,Age,BP,Sugar"
    ```
    """
    try:
        # Validate file type
        if not file.filename.lower().endswith('.pdf'):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only PDF files are supported"
            )
        
        logger.info(f" Parsing medical report: {file.filename}")
        
        if test_names:
            logger.info(f"🔍 Filtering for fields: {test_names}")
        
        # Process the report
        result = await service.parse_and_save_report(file, test_names)
        
        # Return simplified response if filtering was applied
        if test_names:
            logger.info(f"Success: Returning filtered results")
            return JSONResponse(content=result.parsed_data)
        
        # Return full response otherwise
        logger.info(f"Success: Returning complete report")
        return result.model_dump()
        
    except HTTPException:
        raise
    except ValidationError as e:
        logger.error(f" Validation error: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.error(f" Error parsing report: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to parse medical report: {str(e)}"
        )


@router.get(
    "",
    response_model=MedicalReportListResponse,
    summary="List Medical Reports",
    description="Retrieve a paginated list of all medical reports with optional filtering",
    tags=["Medical Reports"]
)
async def list_medical_reports(
    limit: int = Query(
        10,
        ge=1,
        le=100,
        description="Maximum number of reports to return"
    ),
    offset: int = Query(
        0,
        ge=0,
        description="Number of reports to skip for pagination"
    ),
    patient_name: Optional[str] = Query(
        None,
        description="Filter by patient name (partial match)"
    ),
    report_date: Optional[str] = Query(
        None,
        description="Filter by report date (YYYY-MM-DD format)"
    ),
) -> MedicalReportListResponse:
    """
    **List All Medical Reports**
    
    Retrieve a paginated list of medical reports with optional filtering capabilities.
    
    ### Query Parameters:
    - **limit**: Number of reports per page (1-100, default: 10)
    - **offset**: Skip number of reports for pagination (default: 0)
    - **patient_name**: Filter by patient name (optional)
    - **report_date**: Filter by report date (optional, format: YYYY-MM-DD)
    
    ### Response:
    ```json
    {
        "reports": [...],
        "total": 50,
        "limit": 10,
        "offset": 0
    }
    ```
    
    ### Example Usage:
    ```bash
    # Get first 10 reports
    curl "http://localhost:8092/api/v1/medical-reports"
    
    # Get next 10 reports
    curl "http://localhost:8092/api/v1/medical-reports?offset=10"
    
    # Filter by patient name
    curl "http://localhost:8092/api/v1/medical-reports?patient_name=John"
    ```
    """
    try:
        logger.info(f"📋 Listing reports (limit={limit}, offset={offset})")
        
        result = await service.get_all_reports(
            limit=limit,
            offset=offset,
            patient_name=patient_name,
            report_date=report_date,
        )
        
        logger.info(f"Success: Retrieved {len(result.reports)} reports")
        return result
        
    except Exception as e:
        logger.error(f" Error listing reports: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list medical reports: {str(e)}"
        )


@router.get(
    "/{report_id}",
    response_model=MedicalReportParseResponse,
    summary="Get Medical Report",
    description="Retrieve a specific medical report by its unique ID",
    tags=["Medical Reports"]
)
async def get_medical_report(
    report_id: str
) -> MedicalReportParseResponse:
    """
    **Get Medical Report by ID**
    
    Retrieve detailed information about a specific medical report.
    
    ### Path Parameters:
    - **report_id**: Unique identifier of the report
    
    ### Response:
    Complete medical report data including parsed content and metadata.
    
    ### Example Usage:
    ```bash
    curl "http://localhost:8092/api/v1/medical-reports/report_123"
    ```
    """
    try:
        logger.info(f"🔍 Retrieving report: {report_id}")
        
        result = await service.get_report_by_id(report_id)
        
        if not result:
            logger.warning(f" Report not found: {report_id}")
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Report '{report_id}' not found"
            )
        
        logger.info(f"Success: Retrieved report: {report_id}")
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f" Error retrieving report: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to retrieve medical report: {str(e)}"
        )


@router.delete(
    "/{report_id}",
    response_model=MedicalReportDeleteResponse,
    summary="Delete Medical Report",
    description="Permanently delete a medical report by its unique ID",
    tags=["Medical Reports"]
)
async def delete_medical_report(
    report_id: str
) -> MedicalReportDeleteResponse:
    """
    **Delete Medical Report**
    
    Permanently remove a medical report and its associated data from storage.
    
    ### Path Parameters:
    - **report_id**: Unique identifier of the report to delete
    
    ### Response:
    ```json
    {
        "id": "report_123",
        "status": "deleted",
        "timestamp": "2025-10-28T12:00:00"
    }
    ```
    
    ### Example Usage:
    ```bash
    curl -X DELETE "http://localhost:8092/api/v1/medical-reports/report_123"
    ```
    """
    try:
        logger.info(f"Deleting: Deleting report: {report_id}")
        
        result = await service.delete_report(report_id)
        
        if not result:
            logger.warning(f" Report not found for deletion: {report_id}")
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Report '{report_id}' not found"
            )
        
        logger.info(f"Success: Deleted report: {report_id}")
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f" Error deleting report: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete medical report: {str(e)}"
        )
