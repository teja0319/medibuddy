"""
API v1 route definitions
Following Google API standards for endpoint organization
"""

from fastapi import APIRouter

from server.api.v1.handlers import health, medical_reports

# Create main router without redundant tags
router = APIRouter()

# Include handlers with clean tag structure
router.include_router(health.router, prefix="/health", tags=["Health"])
router.include_router(medical_reports.router, prefix="/medical-reports", tags=["Medical Reports"])
