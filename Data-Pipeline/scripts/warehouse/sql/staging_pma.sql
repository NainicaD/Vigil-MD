-- Staging: pma (openFDA device/pma). One row per PMA decision: the original approval
-- (no supplement number) or a supplement. build_staging.py fills in the raw table name,
-- defines norm_date / norm_mfr, and adds record_hash, the null-key filter and the dedup.
SELECT
  'pma'                                                         AS source,
  CONCAT(NULLIF(TRIM(JSON_VALUE(payload, '$.pma_number')), ''),
         IFNULL(NULLIF(TRIM(JSON_VALUE(payload, '$.supplement_number')), ''), ''))
                                                                AS source_record_id,
  NULLIF(TRIM(JSON_VALUE(payload, '$.pma_number')), '')         AS pma_number,
  NULLIF(TRIM(JSON_VALUE(payload, '$.supplement_number')), '')  AS supplement_number,
  NULLIF(TRIM(JSON_VALUE(payload, '$.applicant')), '')          AS manufacturer_name_raw,
  norm_mfr(JSON_VALUE(payload, '$.applicant'))                  AS manufacturer_name_norm,
  NULLIF(TRIM(JSON_VALUE(payload, '$.trade_name')), '')         AS device_name_raw,
  NULLIF(TRIM(JSON_VALUE(payload, '$.generic_name')), '')       AS generic_name,
  NULLIF(TRIM(JSON_VALUE(payload, '$.product_code')), '')       AS product_code,
  NULLIF(TRIM(JSON_VALUE(payload, '$.advisory_committee')), '') AS advisory_committee,
  NULLIF(TRIM(JSON_VALUE(payload, '$.openfda.device_class')), '') AS device_class,
  NULLIF(TRIM(JSON_VALUE(payload, '$.supplement_type')), '')    AS supplement_type,
  NULLIF(TRIM(JSON_VALUE(payload, '$.supplement_reason')), '')  AS supplement_reason,
  NULLIF(TRIM(JSON_VALUE(payload, '$.decision_code')), '')      AS decision_code,
  -- 1900-01-01 is FDA's "date unknown" (5 received dates of old N-numbered approvals in the
  -- 2026-12-07 export), so it becomes NULL.
  NULLIF(norm_date(JSON_VALUE(payload, '$.decision_date')), DATE '1900-01-01') AS record_date,
  NULLIF(norm_date(JSON_VALUE(payload, '$.date_received')), DATE '1900-01-01') AS date_received,
  NULLIF(TRIM(JSON_VALUE(payload, '$.expedited_review_flag')), '') AS expedited_review_flag,
  NULLIF(TRIM(JSON_VALUE(payload, '$.docket_number')), '')      AS docket_number,
  NULLIF(TRIM(JSON_VALUE(payload, '$.ao_statement')), '')       AS ao_statement,
  _ingest_date,
  _loaded_at
FROM `__RAW_TABLE__`
WHERE _ingest_date = @ingest_date
