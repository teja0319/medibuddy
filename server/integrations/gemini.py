"""
Google Gemini AI integration for medical document parsing
"""

import json
import logging
import tempfile
import os
from typing import Dict, Any, Optional, List
import google.generativeai as genai

logger = logging.getLogger(__name__)


class GeminiParser:
    """Google Gemini AI client for parsing medical documents"""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash"):
        """
        Initialize Gemini parser

        Args:
            api_key: Google Generative AI API key
            model: Model name to use (default: gemini-2.5-flash)
        """
        logger.info("Initializing Gemini Parser")
        logger.info(f"Model: {model}")
        logger.info(f"API Key present: {bool(api_key)}")
        
        if not api_key:
            logger.error("GEMINI_API_KEY is missing")
            raise ValueError("GEMINI_API_KEY is required")

        self.api_key = api_key
        self.model_name = model
        
        try:
            genai.configure(api_key=api_key)
            logger.info("Gemini API configured successfully")
            
            # Configure for faster responses with maintained quality
            generation_config = {
                "temperature": 0,  # Deterministic for medical data
                "top_p": 0.95,
                "top_k": 40,
                "max_output_tokens": 32768,  # Increased for large medical reports (30-50+ tests)
                "response_mime_type": "application/json",  # Force JSON response
            }
            
            self.model = genai.GenerativeModel(model, generation_config=generation_config)
            logger.info(f"Gemini model '{model}' initialized successfully with optimized config")
        except Exception as e:
            logger.error(f"Failed to initialize Gemini: {e}")
            raise

    def _validate_extracted_data(self, data: Dict[str, Any]) -> List[str]:
        """
        Validate extracted data for common sense errors
        
        Returns:
            List of validation error messages (empty if all OK)
        """
        issues = []
        
        test_results = data.get("TestResults", [])
        if not test_results:
            return issues
        
        # Check if we have a suspiciously low number of tests
        # Most medical reports have at least 10-15 tests
        if len(test_results) < 5:
            issues.append(
                f"⚠️ SUSPICIOUSLY FEW TESTS: Only {len(test_results)} tests extracted. "
                f"Most medical reports have 10-50 tests. Did you skip rows in the table?"
            )
        
        # Check for tests with empty values (test name found but value missing)
        empty_value_tests = []
        for test in test_results:
            test_name = test.get("TestName", "").strip()
            value = str(test.get("Value", "")).strip()
            
            # Skip tests that are legitimately empty (not in PDF)
            # But flag important medical tests that should have values
            if test_name and not value:
                # Common important tests that should ALWAYS have values
                important_tests = [
                    "cholesterol", "triglyceride", "glucose", "hemoglobin", "rbc", 
                    "wbc", "platelet", "creatinine", "bilirubin", "ldl", "hdl", "vldl",
                    "alt", "ast", "albumin", "protein", "calcium", "sodium", "potassium"
                ]
                
                test_lower = test_name.lower()
                if any(keyword in test_lower for keyword in important_tests):
                    empty_value_tests.append(test_name)
        
        if empty_value_tests:
            issues.append(
                f"EMPTY VALUES: Found test names with missing values: {', '.join(empty_value_tests)}. "
                f"These tests exist in the table but values were not extracted. Go back and read the VALUES carefully!"
            )
        
        # Track Value+Unit combinations
        value_unit_combos = {}
        
        for test in test_results:
            test_name = test.get("TestName", "").strip()
            value = str(test.get("Value", "")).strip()
            unit = test.get("Unit", "").strip()
            
            if not test_name or not value:
                continue
            
            # Create combo key
            combo = f"{value}|{unit}"
            
            # Check for duplicate value+unit pairs in different tests
            if combo in value_unit_combos:
                # Allow some exceptions (empty values, text values, common ranges)
                if value and value not in ["", "0", "Negative", "Positive", "Normal", "MODERATE"]:
                    previous_test = value_unit_combos[combo]
                    issues.append(
                        f"DUPLICATE VALUE: '{test_name}' and '{previous_test}' both have Value='{value}' Unit='{unit}'. "
                        f"This is impossible - each test should have its own unique value!"
                    )
            else:
                value_unit_combos[combo] = test_name
        
        # Check for specific impossible combinations
        for test in test_results:
            test_name = test.get("TestName", "").strip().lower()
            value = str(test.get("Value", "")).strip()
            unit = test.get("Unit", "").strip().upper()
            
            # Height should never have KG
            if "height" in test_name and unit in ["KG", "LBS"]:
                issues.append(
                    f"WRONG UNIT: '{test.get('TestName')}' has Unit='{unit}'. "
                    f"Height should have CM, INCHES, or M - not weight units!"
                )
            
            # Weight should never have CM, INCHES, M
            if ("weight" in test_name or "body weight" in test_name) and unit in ["CM", "INCHES", "M"]:
                issues.append(
                    f"WRONG UNIT: '{test.get('TestName')}' has Unit='{unit}'. "
                    f"Weight should have KG, LBS, or G - not length units!"
                )
            
            # BMI should have kg/m²
            if "bmi" in test_name and unit and unit.lower() not in ["kg/m²", "kg/m2", ""]:
                issues.append(
                    f"WRONG UNIT: '{test.get('TestName')}' has Unit='{unit}'. "
                    f"BMI should have 'kg/m²' unit!"
                )
        
        return issues

    def _fix_validation_issues(self, uploaded_file, original_data: Dict[str, Any], issues: List[str]) -> Dict[str, Any]:
        """
        Ask Gemini to fix the validation issues by re-extracting problematic tests
        
        Returns:
            Fixed data or None if fix failed
        """
        try:
            issues_text = "\n".join([f"{i+1}. {issue}" for i, issue in enumerate(issues)])
            
            fix_prompt = f"""
YOUR PREVIOUS EXTRACTION HAD CRITICAL ERRORS:

{issues_text}

🚨 YOU MUST FIX THESE ERRORS! 🚨

COMMON PROBLEMS TO FIX:
1. EMPTY VALUES: You found the test name but didn't extract the value from the same row
   - Example: "Cholesterol-Total" test name found, but Value is empty
   - FIX: Go to that row in the PDF and read the Result column value
   
2. DUPLICATE VALUES: Same value used for different tests
   - FIX: Each test has its OWN unique value from its OWN row
   
3. WRONG UNITS: Weight with CM units, Height with KG units
   - FIX: Match unit to the test type (Height→CM, Weight→KG)

EXTRACTION RULES:
- For EACH test name, read the SAME ROW to get Value, Unit, and ReferenceRange
- If test name exists, the value MUST be in the same row - read it carefully
- Don't skip values because they're hard to read or unclear
- Extract the EXACT value from the Result/Value column

Here's your previous (INCORRECT) extraction:
{json.dumps(original_data, indent=2)}

TASK: Return the CORRECTED JSON with ALL values filled in.
Focus especially on tests with empty values - go back to the PDF and find their values!
"""
            
            logger.info("Sending fix request to Gemini...")
            response = self.model.generate_content([fix_prompt, uploaded_file])
            
            if not response:
                logger.error("No response from Gemini during fix")
                return None
            
            # Check finish_reason before accessing text
            if hasattr(response, 'candidates') and response.candidates:
                finish_reason = response.candidates[0].finish_reason
                if finish_reason != 1:
                    logger.error(f"Fix response blocked. Finish reason: {finish_reason}")
                    return None
            
            try:
                response_text = response.text
            except (ValueError, AttributeError) as e:
                logger.error(f"Could not access fix response text: {e}")
                return None
            
            fixed_data = self._extract_json(response_text)
            
            if fixed_data:
                # Validate the fixed data
                new_issues = self._validate_extracted_data(fixed_data)
                if not new_issues:
                    logger.info("✅ All issues resolved!")
                    return fixed_data
                else:
                    logger.warning(f"⚠️ Still have {len(new_issues)} issues after fix:")
                    for issue in new_issues:
                        logger.warning(f"  - {issue}")
                    return fixed_data  # Return it anyway, verification will catch remaining issues
            
            return None
            
        except Exception as e:
            logger.error(f"Error during fix attempt: {e}")
            return None

    def parse_document(
        self, text_content: str, images: Optional[list] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Parse medical document using Gemini AI

        Args:
            text_content: Extracted text from document
            images: Optional list of images from document

        Returns:
            Parsed medical data as dictionary or None on error
        """
        logger.info("Starting Gemini document parsing")
        logger.info(f"Text content length: {len(text_content) if text_content else 0} characters")
        logger.info(f"Images provided: {len(images) if images else 0}")
        
        try:
            # Prepare content for Gemini
            content_parts = [self._get_parsing_prompt()]
            logger.debug("Parsing prompt added")

            # Add text content
            if text_content:
                content_parts.append(f"DOCUMENT TEXT:\n{text_content}")
                logger.debug(f"Text content added: {len(text_content)} characters")
            else:
                logger.warning("No text content provided")

            # Add images (limit to 5)
            if images:
                for img in images[:5]:
                    content_parts.append(img)
                logger.debug(f"Added {len(images[:5])} images")

            # Generate response
            logger.info("Sending request to Gemini API")
            logger.debug(f"Content parts count: {len(content_parts)}")
            
            response = self.model.generate_content(content_parts)
            
            logger.info("Response received from Gemini")
            logger.debug(f"Response type: {type(response)}")
            
            if not response:
                logger.error("Gemini returned None response")
                return None
            
            if not hasattr(response, 'text'):
                logger.error("Response has no 'text' attribute")
                logger.debug(f"Available attributes: {dir(response)}")
                return None
            
            # Parse JSON response
            response_text = response.text
            logger.debug(f"Response text length: {len(response_text) if response_text else 0} characters")
            logger.debug(f"Response text preview: {response_text[:500] if response_text else 'EMPTY'}")
            
            parsed_data = self._extract_json(response_text)

            if parsed_data:
                logger.info("Document parsed successfully by Gemini")
                logger.debug(f"Parsed data keys: {list(parsed_data.keys())}")
                return parsed_data
            else:
                logger.error("No valid JSON found in Gemini response")
                logger.debug(f"Full response text: {response_text}")
                return None

        except Exception as e:
            logger.error(f"Error parsing document with Gemini: {type(e).__name__}: {str(e)}")
            logger.exception("Full traceback:")
            raise

    def parse_pdf(self, pdf_bytes: bytes, filename: str = "medical_report.pdf") -> Optional[Dict[str, Any]]:
        """
        Parse PDF document directly using Gemini's native PDF support
        
        Args:
            pdf_bytes: Raw PDF file bytes
            filename: Original filename (for logging)
            
        Returns:
            Parsed medical data as dictionary or None on error
        """
        logger.info("Starting Gemini PDF parsing (native)")
        logger.info(f"PDF filename: {filename}")
        logger.info(f"PDF size: {len(pdf_bytes)} bytes")
        
        try:
            # Save PDF to temporary file (Gemini File API requires file path)
            with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as tmp_file:
                tmp_file.write(pdf_bytes)
                tmp_file_path = tmp_file.name
            
            logger.debug(f"Saved PDF to temporary file: {tmp_file_path}")
            
            try:
                # Upload PDF to Gemini
                logger.info("Uploading PDF to Gemini File API")
                uploaded_file = genai.upload_file(tmp_file_path, mime_type="application/pdf")
                logger.info("PDF uploaded successfully")
                logger.debug(f"File URI: {uploaded_file.uri}")
                logger.debug(f"File name: {uploaded_file.name}")
                
                # Create prompt
                prompt = self._get_parsing_prompt()
                
                # Generate content from PDF
                logger.info("Generating content from PDF")
                content_parts = [prompt, uploaded_file]
                response = self.model.generate_content(content_parts)
                
                logger.info("Response received from Gemini")
                
                # Check if response is valid before accessing text
                if not response:
                    logger.error("No response from Gemini")
                    return None
                
                # Check finish_reason before accessing text
                if hasattr(response, 'candidates') and response.candidates:
                    finish_reason = response.candidates[0].finish_reason
                    if finish_reason != 1:  # 1 = STOP (normal completion)
                        logger.error(f"Gemini response blocked or incomplete. Finish reason: {finish_reason}")
                        logger.error("This usually means: 2=MAX_TOKENS, 3=SAFETY, 4=RECITATION, 5=OTHER")
                        if finish_reason == 2:
                            logger.error("Response exceeded max tokens. The prompt or response is too long.")
                        elif finish_reason == 3:
                            logger.error("Response blocked by safety filters.")
                        return None
                
                try:
                    response_text = response.text
                except (ValueError, AttributeError) as e:
                    logger.error(f"Could not access response text: {e}")
                    return None
                logger.debug(f"Response text length: {len(response_text)} characters")
                logger.debug(f"Response preview: {response_text[:500]}")
                
                # Parse JSON from response
                parsed_data = self._extract_json(response_text)
                
                if parsed_data:
                    logger.info("PDF parsed successfully by Gemini")
                    logger.debug(f"Parsed data keys: {list(parsed_data.keys())}")
                    
                    # Log extraction completeness
                    test_count = len(parsed_data.get("TestResults", []))
                    logger.info(f"📊 Extracted {test_count} tests from PDF")
                    
                    if test_count < 5:
                        logger.warning(f"⚠️ Only {test_count} tests extracted - this seems low for a medical report")
                    
                    # CRITICAL: Validate for common sense errors (duplicate values, wrong units)
                    validation_issues = self._validate_extracted_data(parsed_data)
                    
                    if validation_issues:
                        logger.error(f"❌ VALIDATION FAILED: Found {len(validation_issues)} critical issues")
                        for issue in validation_issues:
                            logger.error(f"  - {issue}")
                        
                        # Force Gemini to fix the issues
                        logger.info("Attempting to fix validation issues...")
                        fixed_data = self._fix_validation_issues(uploaded_file, parsed_data, validation_issues)
                        
                        if fixed_data:
                            logger.info("✅ Issues fixed successfully")
                            return fixed_data
                        else:
                            logger.warning("⚠️ Could not fix all issues, returning original data")
                            return parsed_data
                    else:
                        logger.info("✅ Validation passed - no common sense errors detected")
                    
                    return parsed_data
                else:
                    logger.error("No valid JSON found in response")
                    return None
                    
            finally:
                # Clean up temp file
                try:
                    os.unlink(tmp_file_path)
                    logger.debug("Cleaned up temporary file")
                except Exception as e:
                    logger.warning(f"Failed to delete temporary file: {e}")
                    
        except Exception as e:
            logger.error(f"Error parsing PDF with Gemini: {type(e).__name__}: {str(e)}")
            logger.exception("Full traceback:")
            raise

    def verify_extracted_values(self, pdf_bytes: bytes, extracted_data: Dict[str, Any], filename: str = "medical_report.pdf") -> Dict[str, Any]:
        """
        VERIFICATION CHECK 1: Cross-check extracted values against PDF
        Gemini re-reads the PDF and verifies each extracted value is actually present
        
        Args:
            pdf_bytes: Original PDF file bytes
            extracted_data: The data extracted in first pass
            filename: Original filename
            
        Returns:
            Verification results with status for each field
        """
        logger.info("🔍 VERIFICATION CHECK 1: Starting value verification")
        logger.info(f"Verifying {len(extracted_data)} top-level keys")
        
        try:
            # Save PDF to temporary file
            with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as tmp_file:
                tmp_file.write(pdf_bytes)
                tmp_file_path = tmp_file.name
            
            try:
                # Upload PDF to Gemini
                uploaded_file = genai.upload_file(tmp_file_path, mime_type="application/pdf")
                
                # Create verification prompt
                verification_prompt = f"""
VERIFICATION CHECK 1 - Cross-check extracted values for 100% accuracy:

EXTRACTED DATA:
{json.dumps(extracted_data, indent=2)}

TASK: Re-read PDF and verify EVERY field matches exactly.

🚨 CRITICAL: CHECK FOR MISSING ROWS! 🚨
- Count the TOTAL number of rows in the PDF results table
- Count the number of tests in the extracted JSON
- If counts don't match → identify which tests are MISSING
- Example: If PDF has 30 rows but JSON has 25 tests → find the 5 missing tests

VERIFICATION RULES:
1. For EACH TestResult entry:
   ✓ TestName exists in PDF Test Name column (exact match)
   ✓ Value matches PDF Result column (exact, no rounding)
   ✓ Unit matches PDF Units column (exact, case-sensitive)
   ✓ ReferenceRange matches PDF Reference Range column (complete, with MALE/FEMALE if present)

2. Check for MISSING TESTS:
   ✓ Count rows in PDF table (scan entire document, there may be multiple tables)
   ✓ Count tests in extracted JSON
   ✓ If mismatch → list missing test names
   ✓ Common omissions: Tests in middle of long tables (Cholesterol-Total, HDL, LDL, etc.)
   ✓ Lipid panels often missed: Total Cholesterol, Triglycerides, HDL, LDL, VLDL

3. Check for DUPLICATES:
   - If "BODY WEIGHT" in PDF but extracted has both "Weight" and "BODY WEIGHT" → mark duplicate

4. Patient gender verified from demographics section

RETURN JSON:
{{
  "pdf_row_count": <total rows in PDF table>,
  "extracted_test_count": <tests in JSON>,
  "verification_summary": {{
    "total_fields_checked": <number>,
    "verified_correct": <number>,
    "incorrect_values": <number>,
    "duplicate_fields": <number>,
    "missing_tests": <number of missing tests>
  }},
  "missing_tests": [
    {{
      "test_name": "name of missing test",
      "value": "value from PDF",
      "unit": "unit from PDF",
      "reference_range": "range from PDF",
      "notes": "where in PDF this test appears (e.g., 'Row 15 in Lipid Profile section')"
    }}
  ],
  "field_verifications": [
    {{
      "field_path": "TestResults[0].Value",
      "extracted_value": "value that was extracted",
      "verification_status": "VERIFIED|INCORRECT|NOT_FOUND|DUPLICATE",
      "actual_value_in_pdf": "what you actually see in the PDF (if different)",
      "notes": "explanation of any issues"
    }}
  ],
  "duplicate_tests": [
    {{
      "test_name_1": "first duplicate name",
      "test_name_2": "second duplicate name",
      "action": "Keep test_name_1, remove test_name_2"
    }}
  ]
}}

VERIFICATION RULES - BE ULTRA STRICT:
- VERIFIED: Value exists EXACTLY in PDF and context is 100% correct
- INCORRECT: Value exists but is wrong/misread/different
- NOT_FOUND: Field/value does NOT exist in PDF at all (was hallucinated/fabricated)
- WRONG_CONTEXT: Value exists but belongs to a different field/test
- DUPLICATE: Test name appears multiple times (different variations of same test)

SPECIAL ATTENTION:
- Patient gender: Verify it's correctly extracted (look in demographics section)
- Body composition tests: Only mark as VERIFIED if the EXACT test name appears in body composition section
- Lab results: Verify each test name matches EXACTLY what's in the lab report table
- Vitals: Confirm each vital sign is actually measured and recorded
- Reference ranges: 
  * Verify they exist (search thoroughly - reference ranges almost always present)
  * Verify GENDER-SPECIFIC ranges include both MALE and FEMALE labels
  * Check table headers, adjacent columns, row labels, footnotes
- Duplicates:
  * "Weight" vs "Body Weight" → keep PDF's exact name, remove other
  * "Skeletal Mass" vs "Skeletal Muscle" → keep only what exists in PDF

STRICT POLICY:
- If you're not 100% certain a value exists in the PDF → mark as NOT_FOUND
- If field name doesn't exactly match what's in PDF → mark as WRONG_CONTEXT
- If value is slightly different from PDF → mark as INCORRECT
- If test appears twice with similar names → mark duplicate as DUPLICATE
- If reference range missing but test exists → RE-READ PDF multiple times to find it
- Don't give benefit of doubt - be STRICT and PRECISE
- Read the PDF at least 2-3 times to ensure thoroughness
"""
                
                # Generate verification response
                logger.info("Sending verification request to Gemini")
                response = self.model.generate_content([verification_prompt, uploaded_file])
                
                if not response:
                    logger.error("No verification response from Gemini")
                    return {"error": "No response from Gemini"}
                
                # Check finish_reason before accessing text
                if hasattr(response, 'candidates') and response.candidates:
                    finish_reason = response.candidates[0].finish_reason
                    if finish_reason != 1:
                        logger.error(f"Verification response blocked. Finish reason: {finish_reason}")
                        return {"error": f"Response blocked, finish_reason: {finish_reason}"}
                
                try:
                    response_text = response.text
                except (ValueError, AttributeError) as e:
                    logger.error(f"Could not access verification response text: {e}")
                    return {"error": str(e)}
                
                # Parse verification results
                verification_results = self._extract_json(response_text)
                
                if verification_results:
                    logger.info("✅ Verification check 1 completed")
                    summary = verification_results.get("verification_summary", {})
                    logger.info(f"   Total fields checked: {summary.get('total_fields_checked', 0)}")
                    logger.info(f"   Verified correct: {summary.get('verified_correct', 0)}")
                    logger.info(f"   Incorrect values: {summary.get('incorrect_values', 0)}")
                    logger.info(f"   Missing values: {summary.get('missing_values', 0)}")
                    return verification_results
                else:
                    logger.error("Could not parse verification results")
                    return {"error": "Failed to parse verification results"}
                    
            finally:
                # Clean up temp file
                try:
                    os.unlink(tmp_file_path)
                except Exception as e:
                    logger.warning(f"Failed to delete temp file: {e}")
                    
        except Exception as e:
            logger.error(f"Verification check 1 failed: {type(e).__name__}: {str(e)}")
            logger.exception("Full traceback:")
            return {"error": str(e)}

    def verify_context_accuracy(self, pdf_bytes: bytes, test_results: list, filename: str = "medical_report.pdf") -> Dict[str, Any]:
        """
        VERIFICATION CHECK 2: Verify context accuracy of specific test results
        Focuses on lab results, vitals, and body composition to ensure correct field-value mapping
        
        Args:
            pdf_bytes: Original PDF file bytes
            test_results: List of test results to verify (TestName, Value, Unit, ReferenceRange, RiskLevel)
            filename: Original filename
            
        Returns:
            Context verification results
        """
        logger.info("🔍 VERIFICATION CHECK 2: Starting context accuracy verification")
        logger.info(f"Verifying {len(test_results)} test results")
        
        try:
            # Save PDF to temporary file
            with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as tmp_file:
                tmp_file.write(pdf_bytes)
                tmp_file_path = tmp_file.name
            
            try:
                # Upload PDF to Gemini
                uploaded_file = genai.upload_file(tmp_file_path, mime_type="application/pdf")
                
                # Create context verification prompt
                context_prompt = f"""
VERIFICATION CHECK 2 - Verify test results context and accuracy:

TEST RESULTS:
{json.dumps(test_results, indent=2)}

TASK: Re-read PDF and verify each test is correct (value not swapped, unit appropriate, range correct).

VERIFICATION RULES:
1. For EACH test:
   ✓ Value assigned to correct test (not swapped with another)
   ✓ Unit is appropriate (HEIGHT should be CM not KG)
   ✓ ReferenceRange matches the test
   ✓ RiskLevel calculated correctly using patient's gender

2. Patient gender from demographics (Male/Female)

3. For gender-specific ranges:
   - If range is "MALE: 11-21 FEMALE: 21-30" and patient is Male
   - Risk calculation should use "11-21" only

4. Tests NOT in PDF should be marked NOT_IN_PDF

RETURN JSON:
{{
  "patient_gender": "Male or Female",
  "context_verification_summary": {{
    "total_tests_checked": <number>,
    "context_correct": <number>,
    "wrong_value_assigned": <number>,
    "tests_not_in_pdf": <number>
  }},
  "test_verifications": [
    {{
      "test_name": "name",
      "status": "CORRECT|WRONG_VALUE|WRONG_UNIT|NOT_IN_PDF|DUPLICATE",
   
4. CHECK FOR DUPLICATES IN TEST RESULTS:
   - Scan for duplicate test names (e.g., "Weight" appearing twice)
   - Similar test names: "Body Weight" vs "Weight", "Skeletal Mass" vs "Skeletal Muscle"
   - Mark duplicates for removal
   
5. COMMON ISSUES TO CHECK:
   - Value from "Weight" accidentally assigned to "Height" or vice versa
   - Values from "Body Fat" swapped with "Skeletal Muscle" or "Skeletal Mass"
   - Blood pressure values assigned to heart rate
   - Cholesterol types (Total, HDL, LDL) mixed up
   - Units incorrect (e.g., Height in kg instead of cm, Weight in cm instead of kg)
   - Tests marked as found when they DON'T exist in PDF
   - Duplicate entries for same test with slightly different names
   
6. GENDER-SPECIFIC REFERENCE RANGE CHECK:
   - Verify patient gender is identified: Male/Female/M/F
   - If PDF shows "MALE: X-Y FEMALE: A-B", verify BOTH are extracted
   - Confirm risk level uses CORRECT gender range for calculation
   - Example: Male patient with Hemoglobin 15.0, range "MALE: 14-16 FEMALE: 12-14" → use MALE range → Normal
   
7. REFERENCE RANGE THOROUGHNESS:
   - Reference ranges ALMOST ALWAYS exist in medical reports
   - If missing, RE-READ PDF multiple times
   - Check: table headers, adjacent columns, row labels, footnotes, legend
   - Don't mark as "missing" until you've checked at least 3 times
   
8. STRICT NON-EXISTENCE CHECK:
   - If test name appears in results but NOT in PDF → mark as NOT_IN_PDF
   - Common false positives: "Skeletal Muscle" (when only "Skeletal Mass" exists)
   - "Metabolic Age", "Protein", "Subcutaneous Fat" (often requested but not in report)
   
9. Return verification report in this JSON format:
{{
  "patient_gender": "Male or Female (extracted from PDF)",
  "context_verification_summary": {{
    "total_tests_checked": <number>,
    "context_correct": <number>,
    "wrong_value_assigned": <number>,
    "unit_incorrect": <number>,
    "reference_range_missing": <number>,
    "reference_range_incorrect": <number>,
    "risk_level_incorrect": <number>,
    "tests_not_in_pdf": <number>,
    "duplicate_tests": <number>
  }},
  "test_verifications": [
    {{
      "test_name": "the test name",
      "extracted_value": "value that was extracted",
      "extracted_unit": "unit that was extracted",
      "extracted_reference_range": "reference range that was extracted",
      "extracted_risk_level": "risk level that was calculated",
      "status": "CORRECT" or "WRONG_VALUE" or "WRONG_UNIT" or "WRONG_CONTEXT" or "NOT_IN_PDF" or "RANGE_INCOMPLETE" or "DUPLICATE",
      "correct_value": "actual value in PDF (if different)",
      "correct_unit": "actual unit in PDF (if different)",
      "correct_reference_range": "actual reference range in PDF with MALE/FEMALE if present",
      "correct_risk_level": "correct risk level based on value vs range for patient's gender",
      "notes": "detailed explanation of any issues found"
    }}
  ],
  "duplicate_tests": [
    {{
      "test_name_1": "first occurrence",
      "test_name_2": "duplicate occurrence",
      "action": "Keep test_name_1, remove test_name_2",
      "reason": "explanation"
    }}
  ]
}}

VERIFICATION RULES - BE ULTRA STRICT:
- CORRECT: Everything matches PDF perfectly (value, unit, reference range, risk level)
- WRONG_VALUE: Value is from a different field, incorrect, or doesn't match PDF
- WRONG_UNIT: Unit doesn't match PDF or is inappropriate for this test
- WRONG_CONTEXT: Value/unit exist but assigned to wrong test name
- NOT_IN_PDF: This test doesn't exist in the PDF at all (hallucinated/fabricated)
- RANGE_INCOMPLETE: Reference range missing MALE/FEMALE labels when PDF shows both
- DUPLICATE: Test appears multiple times with same or similar name

STRICT POLICY:
- If test name NOT found in PDF → mark as NOT_IN_PDF (don't guess or infer)
- If value doesn't match PDF exactly → mark as WRONG_VALUE
- If unit is missing or wrong → mark as WRONG_UNIT
- If gender-specific range not fully extracted → mark as RANGE_INCOMPLETE
- If same test appears twice (e.g., "Weight" and "Body Weight") → mark as DUPLICATE
- If reference range missing → RE-READ PDF at least 3 times before confirming missing
- Risk level must be calculated based on PATIENT'S GENDER for gender-specific ranges
- No benefit of doubt - be STRICT and PRECISE
- Multi-pass verification: Read PDF minimum 2-3 times to ensure accuracy
"""
                
                # Generate context verification response
                logger.info("Sending context verification request to Gemini")
                response = self.model.generate_content([context_prompt, uploaded_file])
                
                if not response:
                    logger.error("No context verification response from Gemini")
                    return {"error": "No response from Gemini"}
                
                # Check finish_reason before accessing text
                if hasattr(response, 'candidates') and response.candidates:
                    finish_reason = response.candidates[0].finish_reason
                    if finish_reason != 1:
                        logger.error(f"Context verification response blocked. Finish reason: {finish_reason}")
                        return {"error": f"Response blocked, finish_reason: {finish_reason}"}
                
                try:
                    response_text = response.text
                except (ValueError, AttributeError) as e:
                    logger.error(f"Could not access context verification response text: {e}")
                    return {"error": str(e)}
                
                # Parse context verification results
                context_results = self._extract_json(response_text)
                
                if context_results:
                    logger.info("✅ Verification check 2 completed")
                    summary = context_results.get("context_verification_summary", {})
                    logger.info(f"   Total tests checked: {summary.get('total_tests_checked', 0)}")
                    logger.info(f"   Context correct: {summary.get('context_correct', 0)}")
                    logger.info(f"   Wrong value assigned: {summary.get('wrong_value_assigned', 0)}")
                    logger.info(f"   Unit incorrect: {summary.get('unit_incorrect', 0)}")
                    logger.info(f"   Reference range issues: {summary.get('reference_range_missing', 0) + summary.get('reference_range_incorrect', 0)}")
                    logger.info(f"   Risk level incorrect: {summary.get('risk_level_incorrect', 0)}")
                    return context_results
                else:
                    logger.error("Could not parse context verification results")
                    return {"error": "Failed to parse context verification results"}
                    
            finally:
                # Clean up temp file
                try:
                    os.unlink(tmp_file_path)
                except Exception as e:
                    logger.warning(f"Failed to delete temp file: {e}")
                    
        except Exception as e:
            logger.error(f"Verification check 2 failed: {type(e).__name__}: {str(e)}")
            logger.exception("Full traceback:")
            return {"error": str(e)}

    @staticmethod
    def _extract_json(text: str) -> Optional[Dict[str, Any]]:
        """
        Extract and parse JSON from Gemini response

        Args:
            text: Gemini response text

        Returns:
            Parsed JSON dictionary or None
        """
        try:
            # Find JSON block
            json_start = text.find("{")
            json_end = text.rfind("}") + 1

            if json_start >= 0 and json_end > json_start:
                json_str = text[json_start:json_end]
                return json.loads(json_str)

            logger.warning("No JSON block found in response")
            return None
        except json.JSONDecodeError as e:
            logger.error(f"JSON parsing error: {str(e)}")
            return None

    @staticmethod
    def _get_parsing_prompt() -> str:
        """
        Get the medical report parsing prompt - FULLY DYNAMIC, NO HARDCODED FIELDS

        Returns:
            Prompt template for Gemini
        """
        return """
EXPERT medical data extraction AI - 100% ACCURACY REQUIRED.

🚨 CRITICAL: EXTRACT EVERY ROW - NO SKIPPING! 🚨

REQUIRED OUTPUT FORMAT:
{
  "patient_info": {
    "gender": "Male or Female (CRITICAL - check demographics/patient info section)"
  },
  "TestResults": [
    {
      "TestName": "EXACT name from PDF Test Name column",
      "Value": "EXACT value from Result column (NO units)",
      "Unit": "EXACT unit from Units column",
      "ReferenceRange": "EXACT range from Reference Range column (include MALE/FEMALE if present)",
      "RiskLevel": "Low|Normal|High (calculated, see rules below)"
    }
  ]
}

EXTRACTION RULES:
1. COMPLETENESS: Count total rows, extract EVERY row, verify count matches
2. TESTNAME: Extract exact text from Test Name column (preserve case/spacing)
3. VALUE: Extract from Result column (NO mixing values between tests!)
   - If TestName extracted, Value MUST be extracted from SAME row
   - Never use Height value for Weight, etc.
4. UNIT: Extract from Units column (Height→CM, Weight→KG, BMI→kg/m²)
5. REFERENCERANGE: Extract complete range (include MALE/FEMALE if present)
6. RISKLEVEL: Calculate based on value vs range (Low/Normal/High)
7. GENDER: Extract from patient demographics (needed for gender-specific ranges)



🚨 RULE: Read ROW BY ROW. Col1→TestName, Col2→Value, Col3→Unit, Col4→Range (SAME ROW only!)

SELF-CHECK BEFORE RETURNING:
1. HEIGHT has CM/INCHES? WEIGHT has KG/LBS? BMI has kg/m²? (If no → value mixing!)
2. Each test value from its OWN row? (Check each one)
3. Empty values? If TestName exists, Value MUST exist (Go read it!)
4. Extracted ALL rows? (Count matches PDF count?)

EXAMPLE: HEIGHT=165 CM, WEIGHT=45 KG, BMI=29 kg/m² (18.5-24.7) → High

Return ONLY valid JSON. No explanations.
"""

