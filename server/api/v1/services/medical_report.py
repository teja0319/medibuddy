"""
Medical Report Service
Business logic layer for medical report operations
Follows service layer pattern with dependency injection
"""

import logging
import uuid
from typing import Dict, Any, Optional, List
from datetime import datetime
from fastapi import UploadFile

from server.integrations.gemini import GeminiParser
from server.integrations.azure import AzureBlobStorage
from server.common.validators import MedicalDataValidator
from server.common.utils import generate_report_id, sanitize_filename
from server.config.settings import get_settings
from server.api.v1.models.common import (
    MedicalReportParseResponse,
    MedicalReportListResponse,
    MedicalReportDeleteResponse,
    ValidationResult,
)

logger = logging.getLogger(__name__)


class MedicalReportService:
    """Service for medical report operations"""

    def __init__(self):
        """Initialize service with dependencies"""
        self.settings = get_settings()
        self.blob_storage = AzureBlobStorage(
            connection_string=self.settings.azure_connection_string,
            container_name=self.settings.azure_container_name,
        )
        self.gemini_parser = GeminiParser(
            api_key=self.settings.gemini_api_key,
            model=self.settings.gemini_model,
        )
        self.validator = MedicalDataValidator()

    async def parse_and_save_report(
        self, file: UploadFile, test_names: Optional[str] = None
    ) -> MedicalReportParseResponse:
        """
        Parse medical report PDF and save to storage

        Args:
            file: Uploaded PDF file
            test_names: Comma-separated list of test names to filter (optional)

        Returns:
            MedicalReportParseResponse with parsed data

        Raises:
            ValidationError: If file validation fails
            ParsingError: If parsing fails
            StorageError: If storage operation fails
        """
        try:
            logger.info("=" * 60)
            logger.info("Starting Starting Medical Report Parsing")
            
            # Validate file
            logger.info("Step 1: Validating file...")
            self._validate_file(file)
            logger.info(f"Success: File validated: {file.filename}")

            # Generate report ID
            report_id = generate_report_id()
            logger.info(f"Step 2: Generated report ID: {report_id}")

            # Read file content
            logger.info("Step 3: Reading file content...")
            content = await file.read()
            logger.info(f"Success: File read: {len(content)} bytes")

            # Parse document with Gemini using native PDF support
            logger.info("Step 4: Parsing PDF with Gemini (native PDF processing)...")
            logger.info("🎉 Using Gemini's native PDF parsing - No text extraction needed!")
            
            parsed_data = self.gemini_parser.parse_pdf(
                pdf_bytes=content,
                filename=file.filename
            )

            logger.info(f"Gemini parse result type: {type(parsed_data)}")
            logger.info(f"Gemini parse result: {parsed_data}")

            if not parsed_data:
                logger.error(" Gemini returned None or empty data")
                raise Exception("Failed to parse medical report: Gemini returned no data")
            
            if not isinstance(parsed_data, dict):
                logger.error(f" Gemini returned invalid type: {type(parsed_data)}")
                raise Exception(f"Failed to parse medical report: Invalid data type {type(parsed_data)}")
            
            logger.info(f"Success: Parsed data keys: {list(parsed_data.keys())}")

            # VERIFICATION CHECK 1: Cross-check all extracted values against PDF
            logger.info("Step 4.5: Running Verification Check 1 - Value verification...")
            verification_results = self.gemini_parser.verify_extracted_values(
                pdf_bytes=content,
                extracted_data=parsed_data,
                filename=file.filename
            )
            logger.info(f"Verification Check 1 completed: {verification_results.get('verification_summary', {})}")
            
            # Apply corrections based on verification results
            if "field_verifications" in verification_results:
                corrections_applied = 0
                fields_removed = 0
                
                # Handle missing tests if verification found them
                if "missing_tests" in verification_results and verification_results["missing_tests"]:
                    missing_count = len(verification_results["missing_tests"])
                    logger.warning(f"⚠️ Verification found {missing_count} missing tests - adding them now")
                    
                    for missing in verification_results["missing_tests"]:
                        test_name = missing.get("test_name")
                        if test_name:
                            # Calculate risk level
                            value = missing.get("value", "")
                            ref_range = missing.get("reference_range", "")
                            risk_level = self._calculate_risk_level(value, ref_range)
                            
                            # Add the missing test to TestResults
                            missing_test = {
                                "TestName": test_name,
                                "Value": value,
                                "Unit": missing.get("unit", ""),
                                "ReferenceRange": ref_range,
                                "RiskLevel": risk_level
                            }
                            
                            if "TestResults" not in parsed_data:
                                parsed_data["TestResults"] = []
                            
                            parsed_data["TestResults"].append(missing_test)
                            logger.info(f"✏️ Added missing test: {test_name} = {value} {missing.get('unit', '')}")
                            corrections_applied += 1
                
                for field_check in verification_results["field_verifications"]:
                    status = field_check.get("verification_status")
                    field_path = field_check.get("field_path", "")
                    
                    if status in ["NOT_FOUND", "DUPLICATE"]:
                        # Remove fields that don't exist in PDF or are duplicates
                        logger.warning(f"⚠️ Removing {'duplicate' if status == 'DUPLICATE' else 'hallucinated'} field: {field_path}")
                        # Parse field path and remove from parsed_data
                        self._remove_field_from_data(parsed_data, field_path)
                        fields_removed += 1
                    
                    elif status == "INCORRECT":
                        # Correct incorrect values
                        actual_value = field_check.get("actual_value_in_pdf")
                        if actual_value:
                            logger.info(f"✏️ Correcting field {field_path}: {field_check.get('extracted_value')} → {actual_value}")
                            self._update_field_in_data(parsed_data, field_path, actual_value)
                            corrections_applied += 1
                
                # Handle duplicate tests if provided
                if "duplicate_tests" in verification_results and verification_results["duplicate_tests"]:
                    for dup in verification_results["duplicate_tests"]:
                        test_to_remove = dup.get("test_name_2")
                        if test_to_remove:
                            logger.warning(f"⚠️ Removing duplicate test: {test_to_remove} (keeping {dup.get('test_name_1')})")
                            # Remove from lab_results if it's there
                            if "lab_results" in parsed_data and isinstance(parsed_data["lab_results"], list):
                                parsed_data["lab_results"] = [
                                    t for t in parsed_data["lab_results"] 
                                    if t.get("test_name", "").lower() != test_to_remove.lower()
                                ]
                                fields_removed += 1
                
                logger.info(f"✅ Verification Check 1: Removed {fields_removed} hallucinated/duplicate fields, corrected {corrections_applied} values")

            # Validate parsed data
            logger.info("Step 5: Validating parsed data...")

            is_valid, errors, warnings, calculated = self.validator.validate_all(
                parsed_data
            )
            logger.info(f"Success: Validation complete - Valid: {is_valid}, Errors: {len(errors)}, Warnings: {len(warnings)}")

            # Determine confidence
            logger.info("Step 6: Calculating confidence score...")
            if not errors and len(warnings) <= 2:
                confidence_score = 0.95
            elif len(errors) <= 2:
                confidence_score = 0.80
            else:
                confidence_score = 0.60
            logger.info(f"Success: Confidence score: {confidence_score}")

            # Save to Azure Blob Storage
            logger.info("Step 7: Saving to Azure Blob Storage...")
            blob_name = self.blob_storage.save(
                report_data=parsed_data,
                original_filename=file.filename,
                report_id=report_id,
            )

            logger.info(f"Success: Report saved: {report_id} -> {blob_name}")

            # Build response
            logger.info("Step 8: Building response...")
            
            # Filter results if test_names provided (AFTER getting full data)
            if test_names:
                logger.info(f"Step 8.5: Filtering results for: {test_names}")
                requested_tests = [name.strip() for name in test_names.split(',')]
                filtered_data = self._filter_from_complete_json(parsed_data, requested_tests)
                logger.info(f"Success: Filtered results ready")
                
                # VERIFICATION CHECK 2: Verify context accuracy of test results
                if "TestResults" in filtered_data:
                    logger.info("Step 8.6: Running Verification Check 2 - Context accuracy verification...")
                    context_verification = self.gemini_parser.verify_context_accuracy(
                        pdf_bytes=content,
                        test_results=filtered_data["TestResults"],
                        filename=file.filename
                    )
                    logger.info(f"Verification Check 2 completed: {context_verification.get('context_verification_summary', {})}")
                    
                    # Apply corrections based on context verification
                    if "test_verifications" in context_verification:
                        context_corrections = 0
                        tests_removed = 0
                        
                        # Extract patient gender for reference range filtering
                        patient_gender = context_verification.get("patient_gender", "").lower()
                        
                        for test_check in context_verification["test_verifications"]:
                            status = test_check.get("status")
                            test_name = test_check.get("test_name")
                            
                            if status in ["WRONG_VALUE", "WRONG_UNIT", "WRONG_CONTEXT", "RANGE_INCOMPLETE"]:
                                # Find and update the test in filtered_data
                                for i, test in enumerate(filtered_data["TestResults"]):
                                    if test.get("TestName") == test_name:
                                        if status == "WRONG_VALUE" and test_check.get("correct_value"):
                                            logger.info(f"✏️ Correcting value for {test_name}: {test.get('Value')} → {test_check.get('correct_value')}")
                                            filtered_data["TestResults"][i]["Value"] = test_check.get("correct_value")
                                            context_corrections += 1
                                        
                                        if status == "WRONG_UNIT" and test_check.get("correct_unit"):
                                            logger.info(f"✏️ Correcting unit for {test_name}: {test.get('Unit')} → {test_check.get('correct_unit')}")
                                            filtered_data["TestResults"][i]["Unit"] = test_check.get("correct_unit")
                                            context_corrections += 1
                                        
                                        # Handle reference range with gender filtering
                                        correct_ref_range = test_check.get("correct_reference_range", "")
                                        if correct_ref_range and correct_ref_range != filtered_data["TestResults"][i].get("ReferenceRange"):
                                            # Filter gender-specific range if patient gender is known
                                            filtered_range = self._filter_gender_specific_range(correct_ref_range, patient_gender)
                                            logger.info(f"✏️ Updating reference range for {test_name}: '{filtered_data['TestResults'][i].get('ReferenceRange')}' → '{filtered_range}'")
                                            filtered_data["TestResults"][i]["ReferenceRange"] = filtered_range
                                            context_corrections += 1
                                        
                                        if test_check.get("correct_risk_level") and test_check.get("correct_risk_level") != filtered_data["TestResults"][i].get("RiskLevel"):
                                            logger.info(f"✏️ Correcting risk level for {test_name}: {filtered_data['TestResults'][i].get('RiskLevel')} → {test_check.get('correct_risk_level')}")
                                            filtered_data["TestResults"][i]["RiskLevel"] = test_check.get("correct_risk_level")
                                            context_corrections += 1
                                        
                                        break
                            
                            elif status == "NOT_IN_PDF":
                                # IMPORTANT: Don't remove tests - keep them with empty values
                                # User wants ALL requested tests in output, even if not in PDF
                                for i, test in enumerate(filtered_data["TestResults"]):
                                    if test.get("TestName") == test_name:
                                        logger.info(f"ℹ️ Test '{test_name}' not in PDF - keeping with empty values")
                                        filtered_data["TestResults"][i]["Value"] = ""
                                        filtered_data["TestResults"][i]["Unit"] = ""
                                        filtered_data["TestResults"][i]["ReferenceRange"] = ""
                                        filtered_data["TestResults"][i]["RiskLevel"] = ""
                                        break
                            
                            elif status == "DUPLICATE":
                                # Remove duplicate tests (keep first occurrence)
                                logger.warning(f"⚠️ Removing duplicate test: {test_name}")
                                # Only remove if it's truly a duplicate, not the first occurrence
                                occurrences = [idx for idx, t in enumerate(filtered_data["TestResults"]) if t.get("TestName") == test_name]
                                if len(occurrences) > 1:
                                    # Remove all but first occurrence
                                    for idx in reversed(occurrences[1:]):
                                        filtered_data["TestResults"].pop(idx)
                        
                        # Handle duplicate tests if provided in duplicate_tests array
                        if "duplicate_tests" in context_verification and context_verification["duplicate_tests"]:
                            for dup in context_verification["duplicate_tests"]:
                                test_to_remove = dup.get("test_name_2")
                                if test_to_remove:
                                    logger.warning(f"⚠️ Removing duplicate test: {test_to_remove} (keeping {dup.get('test_name_1')})")
                                    filtered_data["TestResults"] = [
                                        t for t in filtered_data["TestResults"] 
                                        if t.get("TestName") != test_to_remove
                                    ]
                                    tests_removed += 1
                        
                        # Log patient gender if provided for reference
                        if "patient_gender" in context_verification:
                            logger.info(f"ℹ️ Patient gender: {context_verification['patient_gender']}")
                        
                        logger.info(f"✅ Verification Check 2: Applied {context_corrections} context corrections, removed {tests_removed} non-existent/duplicate tests")
                
                response = MedicalReportParseResponse(
                    id=report_id,
                    file_name=file.filename,
                    status="success" if is_valid else "success_with_warnings",
                    parsed_data=filtered_data,
                    metadata={
                        "validation": {
                            "is_valid": is_valid,
                            "errors": errors,
                            "warnings": warnings,
                            "calculated_fields": calculated,
                        },
                        "blob_name": blob_name,
                        "filtered": True,
                    },
                    confidence_score=confidence_score,
                )
            else:
                response = MedicalReportParseResponse(
                    id=report_id,
                    file_name=file.filename,
                    status="success" if is_valid else "success_with_warnings",
                    parsed_data=parsed_data,
                    metadata={
                        "validation": {
                            "is_valid": is_valid,
                            "errors": errors,
                            "warnings": warnings,
                            "calculated_fields": calculated,
                        },
                        "blob_name": blob_name,
                    },
                    confidence_score=confidence_score,
                )
            
            logger.info("Success: Response built successfully")
            logger.info("=" * 60)

            return response

        except Exception as e:
            logger.error("=" * 60)
            logger.error(f" ERROR in parse_and_save_report:")
            logger.error(f"Error type: {type(e).__name__}")
            logger.error(f"Error message: {str(e)}")
            logger.exception("Full traceback:")
            logger.error("=" * 60)
            raise

    async def get_all_reports(
        self,
        limit: int = 10,
        offset: int = 0,
        patient_name: Optional[str] = None,
        report_date: Optional[str] = None,
    ) -> MedicalReportListResponse:
        """
        Retrieve all reports with optional filtering

        Args:
            limit: Maximum number of reports
            offset: Number to skip
            patient_name: Filter by patient name
            report_date: Filter by date

        Returns:
            MedicalReportListResponse with paginated results
        """
        try:
            logger.info(
                f"Listing reports: limit={limit}, offset={offset}, "
                f"patient_name={patient_name}, report_date={report_date}"
            )

            # Get all reports from storage
            all_reports = self.blob_storage.list_all()

            # Apply filters
            if patient_name or report_date:
                filtered_reports = self.blob_storage.search(
                    patient_name=patient_name, report_date=report_date
                )
            else:
                filtered_reports = all_reports

            # Apply pagination
            total = len(filtered_reports)
            paginated = filtered_reports[offset : offset + limit]

            # Convert to response models
            reports = [
                MedicalReportParseResponse(
                    id=report.get("reportId", "unknown"),
                    file_name=report.get("fileName", "unknown"),
                    status="success",
                    parsed_data=report,
                    created_at=datetime.fromisoformat(
                        report.get("uploadedAt", datetime.utcnow().isoformat())
                    ),
                )
                for report in paginated
            ]

            return MedicalReportListResponse(
                reports=reports, total=total, limit=limit, offset=offset
            )

        except Exception as e:
            logger.error(f"Error listing reports: {str(e)}")
            raise

    async def get_report_by_id(self, report_id: str) -> Optional[MedicalReportParseResponse]:
        """
        Retrieve specific report by ID

        Args:
            report_id: Unique report identifier

        Returns:
            MedicalReportParseResponse or None

        Raises:
            NotFoundError: If report not found
        """
        try:
            logger.info(f"Retrieving report: {report_id}")

            report_data = self.blob_storage.get(report_id)

            if not report_data:
                logger.warning(f"Report not found: {report_id}")
                return None

            response = MedicalReportParseResponse(
                id=report_data.get("reportId", report_id),
                file_name=report_data.get("fileName", "unknown"),
                status="success",
                parsed_data=report_data,
                created_at=datetime.fromisoformat(
                    report_data.get("uploadedAt", datetime.utcnow().isoformat())
                ),
            )

            return response

        except Exception as e:
            logger.error(f"Error retrieving report: {str(e)}")
            raise

    async def delete_report(self, report_id: str) -> MedicalReportDeleteResponse:
        """
        Delete report by ID

        Args:
            report_id: Unique report identifier

        Returns:
            MedicalReportDeleteResponse with deletion status

        Raises:
            NotFoundError: If report not found
        """
        try:
            logger.info(f"Deleting report: {report_id}")

            deleted = self.blob_storage.delete(report_id)

            if not deleted:
                logger.warning(f"Report not found for deletion: {report_id}")
                return None

            logger.info(f"Report deleted: {report_id}")

            return MedicalReportDeleteResponse(
                id=report_id, status="deleted", timestamp=datetime.utcnow()
            )

        except Exception as e:
            logger.error(f"Error deleting report: {str(e)}")
            raise

    def _validate_file(self, file: UploadFile) -> None:
        """
        Validate uploaded file

        Args:
            file: File to validate

        Raises:
            ValidationError: If file invalid
        """
        from server.core.exceptions import ValidationError

        if not file.filename:
            raise ValidationError("File name is required")

        # Check file extension
        if not any(file.filename.lower().endswith(ext) for ext in self.settings.allowed_extensions):
            raise ValidationError(
                f"Invalid file type. Allowed types: {', '.join(self.settings.allowed_extensions)}"
            )

        # Note: File size validation is handled during upload by FastAPI's UploadFile size limits

    def _calculate_risk_level(self, value: str, reference_range: str) -> str:
        """
        Calculate risk level by comparing value with reference range.
        Fallback logic when Gemini doesn't provide risk_level.
        
        Args:
            value: The test result value
            reference_range: The reference range string (e.g., "12-16", "<5.7", ">100", "90-120/60-80")
            
        Returns:
            "Normal", "High", "Low", or "" if cannot determine
        """
        if not reference_range or not value:
            return ""
        
        try:
            # Parse the value
            value_str = str(value).replace(",", "").strip()
            # Handle BP format like "120/80"
            if "/" in value_str:
                # For BP, we'd need to compare each part separately - skip for now
                return ""
            
            numeric_value = float(value_str)
            
            # Parse different reference range formats
            range_str = reference_range.strip()
            
            # Format: "12-16" or "12 - 16"
            if "-" in range_str and not range_str.startswith("<") and not range_str.startswith(">"):
                parts = range_str.replace(" ", "").split("-")
                if len(parts) == 2:
                    try:
                        lower = float(parts[0])
                        upper = float(parts[1])
                        if numeric_value < lower:
                            return "Low"
                        elif numeric_value > upper:
                            return "High"
                        else:
                            return "Normal"
                    except:
                        pass
            
            # Format: "<5.7" or "< 5.7"
            elif range_str.startswith("<"):
                threshold_str = range_str.replace("<", "").replace("=", "").strip()
                try:
                    threshold = float(threshold_str)
                    if numeric_value <= threshold:
                        return "Normal"
                    else:
                        return "High"
                except:
                    pass
            
            # Format: ">100" or "> 100"
            elif range_str.startswith(">"):
                threshold_str = range_str.replace(">", "").replace("=", "").strip()
                try:
                    threshold = float(threshold_str)
                    if numeric_value >= threshold:
                        return "Normal"
                    else:
                        return "Low"
                except:
                    pass
            
            # Format: "Normal: 12-16" or "Normal Range: 12-16"
            elif ":" in range_str:
                # Extract the range after the colon
                range_part = range_str.split(":")[-1].strip()
                return self._calculate_risk_level(value, range_part)
            
        except Exception as e:
            logger.warning(f"Could not calculate risk level for value '{value}' with range '{reference_range}': {e}")
        
        return ""

    def _validate_value_context(self, test_name: str, value: str, unit: str) -> tuple:
        """
        Validate if the value makes sense for the given test name using pattern matching
        Returns (is_valid, corrected_unit) tuple
        
        Args:
            test_name: Name of the test
            value: The extracted value
            unit: The extracted unit
            
        Returns:
            (is_valid: bool, corrected_unit: str)
        """
        test_name_lower = test_name.lower()
        
        try:
            numeric_val = float(value.replace(",", ""))
        except:
            # Non-numeric value, can't validate
            return (True, unit)
        
        # Pattern-based validation using medical knowledge
        
        # BODY COMPOSITION - should be % not years/kg
        if any(word in test_name_lower for word in ["fat", "water"]) and \
           any(word in test_name_lower for word in ["body", "visceral", "subcutaneous"]):
            if 0 <= numeric_val <= 100:
                return (True, "%")
            return (False, "%")
        
        # MUSCLE/SKELETAL metrics with "rate" or "%" should be percentage
        if any(word in test_name_lower for word in ["muscle", "skeletal"]) and \
           any(word in test_name_lower for word in ["rate", "%", "percentage"]):
            if 0 <= numeric_val <= 100:
                return (True, "%")
            return (False, "%")
        
        # WEIGHT/MASS - should be kg not years/%
        if any(word in test_name_lower for word in ["weight", "mass"]) and \
           not any(word in test_name_lower for word in ["rate", "%", "percentage"]):
            if 10 <= numeric_val <= 300:  # Reasonable human weight range
                return (True, "kg")
            return (False, "kg")
        
        # AGE - should be years not %/kg
        if "age" in test_name_lower:
            if 0 <= numeric_val <= 120:
                return (True, "years")
            return (False, "years")
        
        # BMI
        if "bmi" in test_name_lower:
            if 10 <= numeric_val <= 60:
                return (True, "kg/m²")
            return (False, "kg/m²")
        
        # OXYGEN SATURATION
        if any(word in test_name_lower for word in ["spo2", "oxygen", "o2", "saturation"]):
            if 70 <= numeric_val <= 100:
                return (True, "%")
            return (False, "%")
        
        # HEART RATE
        if any(word in test_name_lower for word in ["heart rate", "pulse", "hr"]) and "breath" not in test_name_lower:
            if 30 <= numeric_val <= 200:
                return (True, "bpm")
            return (False, "bpm")
        
        # TEMPERATURE
        if any(word in test_name_lower for word in ["temp", "temperature"]):
            if 90 <= numeric_val <= 110:
                return (True, "°F")
            elif 35 <= numeric_val <= 42:
                return (True, "°C")
            return (False, "°F")
        
        # BLOOD GLUCOSE
        if any(word in test_name_lower for word in ["glucose", "sugar", "fbs", "rbs", "ppbs"]):
            if 50 <= numeric_val <= 500:
                return (True, "mg/dL")
            return (False, "mg/dL")
        
        # HEMOGLOBIN
        if any(word in test_name_lower for word in ["hemoglobin", "hb", "hgb"]) and "a1c" not in test_name_lower:
            if 5 <= numeric_val <= 20:
                return (True, "g/dL")
            return (False, "g/dL")
        
        # CHOLESTEROL/LIPIDS
        if any(word in test_name_lower for word in ["cholesterol", "ldl", "hdl", "vldl", "triglyceride"]):
            if 50 <= numeric_val <= 500:
                return (True, "mg/dL")
            return (False, "mg/dL")
        
        # If no specific pattern matches, trust the unit
        return (True, unit)

    def _is_value_reasonable_for_field(self, test_name: str, value: str) -> bool:
        """
        Comprehensive sanity check to verify value is reasonable for medical field type.
        Helps prevent false positives (showing non-existent values).
        
        Args:
            test_name: Name of the medical test/field
            value: The extracted value
            
        Returns:
            True if value seems reasonable, False if likely incorrect/hallucinated
        """
        test_name_lower = test_name.lower()
        value_str = str(value).strip().lower()
        
        # Empty or placeholder values are not reasonable
        placeholders = [
            "", "null", "none", "n/a", "na", "not available", "not found",
            "—", "–", "....", "not provided", "not mentioned", "nil", 
            "not tested", "not done", "not applicable", "not recorded",
            "pending", "unavailable", "unknown", "not specified"
        ]
        if value_str in placeholders:
            return False
        
        # Try to extract numeric value
        try:
            # Remove common units and separators
            clean_value = value_str.replace(",", "").replace("%", "").replace("kg", "").replace("cm", "")
            clean_value = clean_value.replace("mg/dl", "").replace("g/dl", "").replace("bpm", "").strip()
            # Handle BP format
            if "/" in clean_value and "bp" in test_name_lower or "pressure" in test_name_lower:
                parts = clean_value.split("/")
                numeric_val = float(parts[0])  # Check systolic
            else:
                numeric_val = float(clean_value)
        except:
            # Non-numeric value - could be valid for some fields (e.g., blood group)
            # Allow text values for certain field types
            if any(word in test_name_lower for word in ["type", "group", "gender", "sex", "blood group"]):
                return len(value_str) > 0 and len(value_str) < 50
            return True  # Allow non-numeric if can't determine
        
        # Sanity ranges for common medical fields
        
        # HEIGHT: 50-250 cm (children to very tall adults)
        if any(word in test_name_lower for word in ["height", "ht", "stature"]):
            return 50 <= numeric_val <= 250
        
        # WEIGHT: 2-300 kg (infants to very heavy adults)
        if any(word in test_name_lower for word in ["weight", "wt", "mass"]) and "lean" not in test_name_lower:
            return 2 <= numeric_val <= 300
        
        # BODY FAT: 0-60%
        if "fat" in test_name_lower and any(word in test_name_lower for word in ["body", "visceral", "subcutaneous"]):
            return 0 <= numeric_val <= 60
        
        # AGE: 0-120 years
        if "age" in test_name_lower:
            return 0 <= numeric_val <= 120
        
        # BMI: 10-60
        if "bmi" in test_name_lower:
            return 10 <= numeric_val <= 60
        
        # OXYGEN SATURATION: 50-100%
        if any(word in test_name_lower for word in ["spo2", "oxygen", "o2 sat", "saturation"]):
            return 50 <= numeric_val <= 100
        
        # HEART RATE: 20-250 bpm
        if any(word in test_name_lower for word in ["heart rate", "pulse", "hr"]) and "breath" not in test_name_lower:
            return 20 <= numeric_val <= 250
        
        # BLOOD PRESSURE: 40-300 mmHg (systolic can be high in hypertension)
        if any(word in test_name_lower for word in ["bp", "pressure", "systolic", "diastolic"]):
            return 40 <= numeric_val <= 300
        
        # TEMPERATURE: 35-43°C or 95-110°F
        if any(word in test_name_lower for word in ["temp", "temperature"]):
            return (35 <= numeric_val <= 43) or (95 <= numeric_val <= 110)
        
        # BLOOD GLUCOSE: 30-600 mg/dL
        if any(word in test_name_lower for word in ["glucose", "sugar", "fbs", "rbs", "ppbs"]):
            return 30 <= numeric_val <= 600
        
        # HEMOGLOBIN: 3-25 g/dL
        if any(word in test_name_lower for word in ["hemoglobin", "hb", "hgb"]) and "a1c" not in test_name_lower:
            return 3 <= numeric_val <= 25
        
        # HEMATOCRIT: 10-70%
        if any(word in test_name_lower for word in ["hematocrit", "hct", "pcv"]):
            return 10 <= numeric_val <= 70
        
        # WBC: 1-50 K/uL
        if any(word in test_name_lower for word in ["wbc", "white blood cell", "leukocyte"]):
            return 1 <= numeric_val <= 50
        
        # RBC: 2-8 M/uL
        if any(word in test_name_lower for word in ["rbc", "red blood cell", "erythrocyte"]) and "count" in test_name_lower:
            return 2 <= numeric_val <= 8
        
        # PLATELET: 20-1000 K/uL
        if any(word in test_name_lower for word in ["platelet", "plt"]):
            return 20 <= numeric_val <= 1000
        
        # CHOLESTEROL/LIPIDS: 50-500 mg/dL
        if any(word in test_name_lower for word in ["cholesterol", "ldl", "hdl", "vldl", "triglyceride", "lipid"]):
            return 50 <= numeric_val <= 500
        
        # CREATININE: 0.3-10 mg/dL
        if any(word in test_name_lower for word in ["creatinine", "creat"]):
            return 0.3 <= numeric_val <= 10
        
        # UREA/BUN: 5-200 mg/dL
        if any(word in test_name_lower for word in ["urea", "bun"]):
            return 5 <= numeric_val <= 200
        
        # LIVER ENZYMES (ALT/AST/ALP): 5-1000 U/L
        if any(word in test_name_lower for word in ["alt", "ast", "alp", "sgpt", "sgot"]):
            return 5 <= numeric_val <= 1000
        
        # BILIRUBIN: 0.1-30 mg/dL
        if "bilirubin" in test_name_lower:
            return 0.1 <= numeric_val <= 30
        
        # HbA1c: 3-15%
        if "a1c" in test_name_lower or "hba1c" in test_name_lower:
            return 3 <= numeric_val <= 15
        
        # TSH: 0.01-100 mIU/L
        if "tsh" in test_name_lower:
            return 0.01 <= numeric_val <= 100
        
        # VITAMIN D: 5-150 ng/mL
        if "vitamin d" in test_name_lower or "vit d" in test_name_lower:
            return 5 <= numeric_val <= 150
        
        # VITAMIN B12: 100-2000 pg/mL
        if "b12" in test_name_lower or "b 12" in test_name_lower:
            return 100 <= numeric_val <= 2000
        
        # If no specific pattern matches, assume reasonable
        # (Could be a less common test)
        return True

    def _get_field_aliases_dynamic(self, field_name: str) -> List[str]:
        """
        Dynamically generate aliases for any medical field using intelligent pattern matching
        This understands medical terminology without hardcoding
        
        Args:
            field_name: The field name requested by user
            
        Returns:
            List of possible aliases
        """
        field_lower = field_name.lower().strip()
        aliases = [field_lower]
        
        # Common variations patterns
        # Add with/without spaces
        aliases.append(field_lower.replace(" ", ""))
        aliases.append(field_lower.replace(" ", "_"))
        aliases.append(field_lower.replace(" ", "-"))
        
        # Add with underscores/hyphens converted to spaces
        if "_" in field_lower or "-" in field_lower:
            aliases.append(field_lower.replace("_", " ").replace("-", " "))
        
        # Medical term understanding - pattern-based
        words = field_lower.split()
        
        # Add abbreviated forms
        if len(words) > 1:
            # First letters abbreviation (e.g., "Body Mass Index" -> "bmi")
            abbrev = "".join([w[0] for w in words if w])
            aliases.append(abbrev)
        
        # Common medical prefixes/suffixes patterns
        if "blood" in field_lower:
            aliases.append(field_lower.replace("blood ", ""))
            aliases.append(field_lower.replace("blood", ""))
        
        if "body" in field_lower:
            aliases.append(field_lower.replace("body ", ""))
            aliases.append(field_lower.replace("body", ""))
        
        if "total" in field_lower:
            aliases.append(field_lower.replace("total ", ""))
            aliases.append(field_lower.replace("total", ""))
        
        if "count" in field_lower:
            aliases.append(field_lower.replace(" count", ""))
            aliases.append(field_lower.replace("count", ""))
        
        # Percentage variations
        if "%" in field_lower or "percentage" in field_lower or "percent" in field_lower:
            base = field_lower.replace("%", "").replace("percentage", "").replace("percent", "").strip()
            aliases.extend([base, base + " %", base + " percentage", base + "%"])
        
        # Common medical synonyms patterns
        synonyms_map = {
            "weight": ["wt", "mass"],
            "height": ["ht", "stature"],
            "pressure": ["bp", "pr"],
            "temperature": ["temp"],
            "rate": ["rt"],
            "saturation": ["sat"],
            "oxygen": ["o2", "spo2"],
            "pulse": ["heart rate", "hr"],
            "sugar": ["glucose"],
            "hemoglobin": ["hb", "hgb", "haemoglobin"],
            "leucocytes": ["wbc", "white blood cell", "leukocytes"],
            "erythrocytes": ["rbc", "red blood cell"],
            "platelets": ["plt", "platelet"],
            "cholesterol": ["chol"],
        }
        
        for key, syns in synonyms_map.items():
            if key in field_lower:
                for syn in syns:
                    aliases.append(field_lower.replace(key, syn))
            for syn in syns:
                if syn in field_lower:
                    aliases.append(field_lower.replace(syn, key))
        
        # Remove duplicates and empty strings
        aliases = list(set([a.strip() for a in aliases if a.strip()]))
        
        return aliases

    def _infer_unit_from_context(self, test_name: str, value: str) -> str:
        """
        Intelligently infer the appropriate unit based on test name pattern and value
        Uses medical knowledge patterns instead of hardcoded lists
        
        Args:
            test_name: Name of the test
            value: The numeric value
            
        Returns:
            Inferred unit string
        """
        test_name_lower = test_name.lower()
        
        # Try to extract numeric value for context
        try:
            numeric_val = float(str(value).replace(",", ""))
        except:
            numeric_val = None
        
        # Pattern-based unit inference using medical knowledge
        
        # DIMENSIONAL MEASUREMENTS
        if any(word in test_name_lower for word in ["height", "ht", "stature", "tall"]):
            return "cm" if numeric_val is None or numeric_val > 10 else "m"
        
        if any(word in test_name_lower for word in ["weight", "wt", "mass"]) and "lean" not in test_name_lower:
            return "kg"
        
        # TEMPERATURE
        if any(word in test_name_lower for word in ["temp", "temperature"]):
            return "°F" if numeric_val is None or numeric_val > 40 else "°C"
        
        # PRESSURE
        if any(word in test_name_lower for word in ["pressure", "bp", "systolic", "diastolic"]):
            return "mmHg"
        
        # HEART/PULSE RATE
        if any(word in test_name_lower for word in ["heart rate", "pulse", "hr", "beat"]) and "breath" not in test_name_lower:
            return "bpm"
        
        if any(word in test_name_lower for word in ["respiration", "breathing", "breath"]):
            return "breaths/min"
        
        # OXYGEN/SATURATION
        if any(word in test_name_lower for word in ["spo2", "oxygen", "o2", "saturation"]):
            return "%"
        
        # BMI
        if "bmi" in test_name_lower or "body mass index" in test_name_lower:
            return "kg/m²"
        
        # BODY COMPOSITION - Pattern matching
        # Percentages
        if any(word in test_name_lower for word in ["fat", "water", "rate", "percentage", "%"]) and \
           any(word in test_name_lower for word in ["body", "visceral", "subcutaneous", "muscle"]):
            return "%"
        
        # Masses in kg
        if any(word in test_name_lower for word in ["muscle", "skeletal", "bone", "protein", "lean"]) and \
           any(word in test_name_lower for word in ["mass", "weight"]):
            return "kg"
        
        # BMR
        if "bmr" in test_name_lower or "basal metabolic" in test_name_lower or "metabolic rate" in test_name_lower:
            return "kcal"
        
        # AGE
        if "age" in test_name_lower:
            return "years"
        
        # BLOOD TESTS - Pattern-based
        
        # Hemoglobin - smart detection
        if any(word in test_name_lower for word in ["hemoglobin", "hb", "hgb", "haemoglobin"]):
            if numeric_val and numeric_val < 10:
                return "%" if "a1c" in test_name_lower or "glycated" in test_name_lower else "g/dL"
            return "g/dL"
        
        if "hba1c" in test_name_lower or "glycated" in test_name_lower or "glycosylated" in test_name_lower:
            return "%"
        
        # GLUCOSE/SUGAR
        if any(word in test_name_lower for word in ["glucose", "sugar", "fbs", "rbs", "ppbs", "fasting", "random"]):
            return "mg/dL"
        
        # LIPID PANEL
        if any(word in test_name_lower for word in ["cholesterol", "ldl", "hdl", "vldl", "triglyceride", "lipid"]):
            return "mg/dL"
        
        # KIDNEY FUNCTION
        if any(word in test_name_lower for word in ["creatinine", "urea", "bun"]):
            return "mg/dL"
        
        if "gfr" in test_name_lower or "glomerular filtration" in test_name_lower:
            return "mL/min/1.73m²"
        
        # LIVER FUNCTION
        if any(word in test_name_lower for word in ["bilirubin", "sgot", "sgpt", "alt", "ast"]):
            return "mg/dL" if "bilirubin" in test_name_lower else "U/L"
        
        # COMPLETE BLOOD COUNT
        if any(word in test_name_lower for word in ["wbc", "white blood", "leucocyte", "leukocyte"]):
            return "cells/μL"
        
        if any(word in test_name_lower for word in ["rbc", "red blood", "erythrocyte"]):
            return "million cells/μL"
        
        if "platelet" in test_name_lower or "plt" in test_name_lower:
            return "thousand/μL"
        
        if any(word in test_name_lower for word in ["pcv", "hct", "hematocrit", "packed cell"]):
            return "%"
        
        # CBC INDICES
        if "mcv" in test_name_lower or "mean corpuscular volume" in test_name_lower:
            return "fL"
        
        if "mch" in test_name_lower and "mchc" not in test_name_lower:
            return "pg"
        
        if "mchc" in test_name_lower or "mean corpuscular hemoglobin concentration" in test_name_lower:
            return "g/dL"
        
        # ELECTROLYTES
        if any(word in test_name_lower for word in ["sodium", "potassium", "chloride", "na", "k", "cl"]) and \
           not any(word in test_name_lower for word in ["urine", "urinary"]):
            return "mEq/L"
        
        # THYROID
        if "tsh" in test_name_lower or "thyroid stimulating" in test_name_lower:
            return "μIU/mL"
        
        if any(word in test_name_lower for word in ["t3", "t4", "thyroxine", "triiodothyronine"]):
            return "ng/dL"
        
        # VITAMINS
        if any(word in test_name_lower for word in ["vitamin d", "vit d", "25-oh"]):
            return "ng/mL"
        
        if any(word in test_name_lower for word in ["vitamin b12", "vit b12", "cobalamin"]):
            return "pg/mL"
        
        # Default: no unit inferred
        return ""

    def _extract_value_and_unit(self, test_name: str, test_value: str, existing_unit: str, existing_ref_range: str = "") -> tuple:
        """
        Extract and separate value from unit in test results
        
        Args:
            test_name: Name of the test (e.g., 'BP', 'Hemoglobin')
            test_value: Raw value from parsing (may contain unit or be a dict)
            existing_unit: Unit field from parsed data (if any)
            existing_ref_range: Reference range from parsed data (if any)
            
        Returns:
            Tuple of (cleaned_value, unit, reference_range)
        """
        import re
        import ast
        
        if not test_value:
            return (test_value, existing_unit, existing_ref_range)
        
        # CRITICAL: Handle case where test_value is a dictionary string from Gemini
        # Example: "{'result': '178', 'unit': 'CM', 'reference_range': ''}"
        if isinstance(test_value, str) and test_value.strip().startswith("{"):
            try:
                # Try to parse as Python dictionary literal
                value_dict = ast.literal_eval(test_value)
                if isinstance(value_dict, dict):
                    # Extract result, unit, and reference_range from dict
                    result = value_dict.get('result', '')
                    unit = value_dict.get('unit', existing_unit or '')
                    ref_range = value_dict.get('reference_range', existing_ref_range or '')
                    # Return the extracted result, unit, and reference_range
                    return (result, unit, ref_range)
            except (ValueError, SyntaxError):
                # If parsing fails, continue with normal processing
                pass
        
        # Handle case where test_value is already a dictionary object
        if isinstance(test_value, dict):
            result = test_value.get('result', '')
            unit = test_value.get('unit', existing_unit or '')
            ref_range = test_value.get('reference_range', existing_ref_range or '')
            return (result, unit, ref_range)
        
        test_value_str = str(test_value).strip()
        
        # If unit is already provided separately and value doesn't contain it, return as-is
        if existing_unit and existing_unit.strip():
            # Check if value contains the unit - if so, extract it
            if existing_unit.lower() in test_value_str.lower():
                # Remove the unit from value
                cleaned_value = re.sub(re.escape(existing_unit), '', test_value_str, flags=re.IGNORECASE).strip()
                return (cleaned_value, existing_unit, existing_ref_range)
            return (test_value_str, existing_unit, existing_ref_range)
        
        # For Blood Pressure: extract value and unit separately
        if test_name.lower() in ["bp", "blood pressure"]:
            # Extract BP reading (e.g., "120/80") and unit (e.g., "mmHg", "mm of Hg")
            bp_match = re.search(r'(\d+/\d+)\s*(mm\s*of\s*Hg|mmHg|mm\s*Hg|mm\s+Hg)?', test_value_str, re.IGNORECASE)
            if bp_match:
                value = bp_match.group(1)
                unit = bp_match.group(2) if bp_match.group(2) else ""
                if unit:
                    unit = unit.strip()
                    # Normalize unit format: "mm of Hg" -> "mmHg"
                    unit = re.sub(r'mm\s*of\s*Hg|mm\s*Hg', 'mmHg', unit, flags=re.IGNORECASE)
                else:
                    unit = "mmHg"  # Default unit for BP
                return (value, unit, existing_ref_range)
        
        # For numeric values with units (e.g., "13.2 g/dL", "95.00 Mg/dl", "172 cm")
        # Match: number (with optional decimal) followed by optional space and unit
        numeric_match = re.match(r'^([\d.]+)\s*(.+)?$', test_value_str)
        if numeric_match:
            value = numeric_match.group(1)
            unit = numeric_match.group(2).strip() if numeric_match.group(2) else ""
            
            # If unit found in value, use it (Gemini already extracted it correctly)
            if unit:
                return (value, unit, existing_ref_range)
            
            # Only infer unit if Gemini didn't provide one AND value has no unit
            # This prevents overriding Gemini's intelligent extraction
            inferred_unit = self._infer_unit_from_context(test_name, value)
            
            # Validate the value and unit make sense together
            is_valid, corrected_unit = self._validate_value_context(test_name, value, inferred_unit)
            return (value, corrected_unit, existing_ref_range)
        
        # If no pattern matches, return as-is
        return (test_value_str, existing_unit, existing_ref_range)

    def _filter_gender_specific_range(self, reference_range: str, patient_gender: str) -> str:
        """
        Filter gender-specific reference ranges to show only the patient's gender portion.
        
        Examples:
            - Male patient + "MALE: 14-16 FEMALE: 12-14" → "14-16"
            - Female patient + "MALE: 14-16 FEMALE: 12-14" → "12-14"
            - Any patient + "10-20" (no gender labels) → "10-20" (unisex)
            - Unknown gender + "MALE: 14-16 FEMALE: 12-14" → full range (safety)
        
        Args:
            reference_range: The reference range string (may contain gender-specific portions)
            patient_gender: The patient's gender ("male", "female", or empty/unknown)
        
        Returns:
            Filtered reference range string showing only relevant portion for patient
        """
        if not reference_range or not reference_range.strip():
            return reference_range
        
        # Normalize gender
        gender = patient_gender.lower().strip() if patient_gender else ""
        
        # Check if range contains gender-specific labels
        range_upper = reference_range.upper()
        has_male = "MALE:" in range_upper
        has_female = "FEMALE:" in range_upper
        
        # If no gender labels found, return as-is (unisex range)
        if not has_male and not has_female:
            return reference_range
        
        # If patient gender is unknown, return full range for safety
        if not gender or gender not in ["male", "female"]:
            logger.warning(f"⚠️ Patient gender unknown or invalid ('{patient_gender}'), returning full reference range: {reference_range}")
            return reference_range
        
        # Parse gender-specific ranges using regex
        import re
        
        try:
            # Pattern to match "MALE: X-Y" or "FEMALE: A-B" (case-insensitive)
            male_pattern = r'MALE\s*:\s*([^,\s]+(?:\s*-\s*[^,\s]+)?)'
            female_pattern = r'FEMALE\s*:\s*([^,\s]+(?:\s*-\s*[^,\s]+)?)'
            
            male_match = re.search(male_pattern, range_upper)
            female_match = re.search(female_pattern, range_upper)
            
            if gender == "male" and male_match:
                filtered = male_match.group(1).strip()
                logger.info(f"🔍 Filtered reference range for MALE patient: '{reference_range}' → '{filtered}'")
                return filtered
            elif gender == "female" and female_match:
                filtered = female_match.group(1).strip()
                logger.info(f"🔍 Filtered reference range for FEMALE patient: '{reference_range}' → '{filtered}'")
                return filtered
            else:
                # Gender specified but no matching range found
                logger.warning(f"⚠️ Could not extract {gender.upper()} range from: {reference_range}")
                return reference_range
                
        except Exception as e:
            logger.error(f"❌ Error filtering gender-specific range: {e}")
            return reference_range

    def _filter_from_complete_json(self, parsed_data: Dict[str, Any], requested_tests: List[str]) -> Dict[str, Any]:
        """
        Filter specific tests from the complete TestResults array with intelligent synonym matching.
        Uses dynamic alias generation to understand ANY medical term.
        
        NEW STRUCTURE HANDLER:
        - Works with unified TestResults array format
        - Each test: {TestName, Value, Unit, ReferenceRange, RiskLevel}
        - All requested tests appear in output (empty values if not in PDF)
        - Synonym matching: "Weight" matches "BODY WEIGHT" in PDF
        
        Args:
            parsed_data: Complete parsed data from Gemini (with TestResults array)
            requested_tests: List of field names or test names to extract

        Returns:
            Dict with patient_info and TestResults containing ONLY requested tests
        """
        logger.info(f"🔍 Starting intelligent filtering for {len(requested_tests)} requested tests")
        
        # Build search mapping dynamically for each requested test
        search_to_requested = {}
        
        for requested in requested_tests:
            # Strip quotes and whitespace
            requested_clean = requested.strip().strip("'\"").strip()
            
            # Generate aliases dynamically using medical knowledge
            aliases = self._get_field_aliases_dynamic(requested_clean)
            
            # Map all aliases back to the original requested name
            for alias in aliases:
                search_to_requested[alias] = requested_clean
            
            logger.info(f"📝 '{requested_clean}' → Aliases: {aliases[:5]}{'...' if len(aliases) > 5 else ''}")
        
        # Initialize result structure
        result = {
            "patient_info": parsed_data.get("patient_info", {}),
            "TestResults": []
        }
        
        # Get TestResults from parsed data
        all_tests = parsed_data.get("TestResults", [])
        
        if not all_tests:
            logger.warning("⚠️ No TestResults found in parsed data")
            # Return empty tests for all requested (they'll be marked NOT_IN_PDF by verification)
            for requested in requested_tests:
                requested_clean = requested.strip().strip("'\"").strip()
                result["TestResults"].append({
                    "TestName": requested_clean,
                    "Value": "",
                    "Unit": "",
                    "ReferenceRange": "",
                    "RiskLevel": ""
                })
            return result
        
        # Track which PDF tests have been used (prevent duplicate matching)
        used_pdf_tests = set()
        
        # Process each requested test IN ORDER
        for requested in requested_tests:
            requested_clean = requested.strip().strip("'\"").strip()
            requested_lower = requested_clean.lower()
            
            # Generate aliases for this requested test
            aliases = self._get_field_aliases_dynamic(requested_clean)
            aliases_lower = [alias.lower() for alias in aliases]
            
            # Try to find a matching test in the PDF data
            matched_test = None
            matched_test_index = None
            
            # First pass: Try exact match
            for idx, test in enumerate(all_tests):
                # Skip if this PDF test was already matched to another requested test
                if idx in used_pdf_tests:
                    continue
                    
                test_name = test.get("TestName", "").strip()
                test_name_lower = test_name.lower()
                
                if test_name_lower in aliases_lower:
                    matched_test = test
                    matched_test_index = idx
                    logger.info(f"✓ Exact match: '{requested_clean}' matched '{test_name}'")
                    break
            
            # Second pass: Try partial/fuzzy match if no exact match
            if not matched_test:
                for idx, test in enumerate(all_tests):
                    # Skip if this PDF test was already matched
                    if idx in used_pdf_tests:
                        continue
                        
                    test_name = test.get("TestName", "").strip()
                    test_name_lower = test_name.lower()
                    test_name_normalized = test_name_lower.replace("_", " ").replace("-", " ").replace(" ", "")
                    
                    for alias in aliases_lower:
                        alias_normalized = alias.replace("_", " ").replace("-", " ").replace(" ", "")
                        
                        # Check if alias is contained in test name or vice versa
                        if (alias_normalized in test_name_normalized or 
                            test_name_normalized in alias_normalized):
                            matched_test = test
                            matched_test_index = idx
                            logger.info(f"✓ Partial match: '{requested_clean}' matched '{test_name}'")
                            break
                    
                    if matched_test:
                        break
            
            # Add test to results (use requested name, but PDF's data)
            if matched_test:
                # Found in PDF - use PDF data but with requested name
                result["TestResults"].append({
                    "TestName": requested_clean,  # Use user's requested name
                    "Value": matched_test.get("Value", ""),
                    "Unit": matched_test.get("Unit", ""),
                    "ReferenceRange": matched_test.get("ReferenceRange", ""),
                    "RiskLevel": matched_test.get("RiskLevel", "")
                })
                # Mark this PDF test as used
                used_pdf_tests.add(matched_test_index)
                logger.info(f"✓ Added: {requested_clean} (from PDF: {matched_test.get('TestName')})")
            else:
                # Not found in PDF - add with empty values (verification will mark as NOT_IN_PDF)
                result["TestResults"].append({
                    "TestName": requested_clean,
                    "Value": "",
                    "Unit": "",
                    "ReferenceRange": "",
                    "RiskLevel": ""
                })
                logger.warning(f"⚠️ Not found in PDF: '{requested_clean}' - added with empty values")
        
        logger.info(f"✅ Filtering complete: {len(result['TestResults'])} tests prepared for verification")
        return result

    def _remove_field_from_data(self, data: Dict[str, Any], field_path: str) -> None:
        """
        Remove a field from parsed data based on dot-notation path
        
        Args:
            data: The parsed data dictionary
            field_path: Path like "vitals.skeletal_muscle" or "body_composition.metabolic_age"
        """
        try:
            parts = field_path.split(".")
            if len(parts) == 1:
                # Top-level field
                if parts[0] in data:
                    del data[parts[0]]
            elif len(parts) == 2:
                # Nested field
                section, field = parts
                if section in data and isinstance(data[section], dict):
                    if field in data[section]:
                        del data[section][field]
            else:
                # Deeper nesting - recursive removal
                current = data
                for part in parts[:-1]:
                    if isinstance(current, dict) and part in current:
                        current = current[part]
                    else:
                        return
                if isinstance(current, dict) and parts[-1] in current:
                    del current[parts[-1]]
        except Exception as e:
            logger.warning(f"Could not remove field {field_path}: {e}")

    def _update_field_in_data(self, data: Dict[str, Any], field_path: str, new_value: Any) -> None:
        """
        Update a field in parsed data based on dot-notation path
        
        Args:
            data: The parsed data dictionary
            field_path: Path like "patient_info.age" or "vitals.weight"
            new_value: The corrected value
        """
        try:
            parts = field_path.split(".")
            if len(parts) == 1:
                # Top-level field
                data[parts[0]] = new_value
            elif len(parts) == 2:
                # Nested field
                section, field = parts
                if section not in data:
                    data[section] = {}
                data[section][field] = new_value
            else:
                # Deeper nesting
                current = data
                for part in parts[:-1]:
                    if part not in current:
                        current[part] = {}
                    current = current[part]
                current[parts[-1]] = new_value
        except Exception as e:
            logger.warning(f"Could not update field {field_path}: {e}")

    def _update_field_in_data(self, data: Dict[str, Any], field_path: str, new_value: Any) -> None:
        """
        Update a field in parsed data based on dot-notation path
        
        Args:
            data: The parsed data dictionary
            field_path: Path like "patient_info.age" or "vitals.weight"
            new_value: The corrected value
        """
        try:
            parts = field_path.split(".")
            if len(parts) == 1:
                # Top-level field
                data[parts[0]] = new_value
            elif len(parts) == 2:
                # Nested field
                section, field = parts
                if section not in data:
                    data[section] = {}
                data[section][field] = new_value
            else:
                # Deeper nesting
                current = data
                for part in parts[:-1]:
                    if part not in current:
                        current[part] = {}
                    current = current[part]
                current[parts[-1]] = new_value
        except Exception as e:
            logger.warning(f"Could not update field {field_path}: {e}")
