BEGIN;
ALTER TABLE analysis_run ADD COLUMN job_uid text;
-- Independent of the conversation retention period. Retry until the Job is
-- absent or Kubernetes has accepted a TTL for the same object.
CREATE TABLE job_cleanup (run_id uuid PRIMARY KEY, job_uid text NOT NULL);
COMMIT;
