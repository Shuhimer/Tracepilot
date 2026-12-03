BEGIN;

DO $$
DECLARE
    storage uuid;
    operation text;
    old_activity timestamptz := '2001-01-01 UTC';
BEGIN
    INSERT INTO personal_storage(owner_id,name) VALUES ('activity-test','Activity test') RETURNING id INTO storage;
    IF NOT EXISTS (SELECT 1 FROM workspace_activity WHERE storage_id=storage AND last_active_at>old_activity) THEN
        RAISE EXCEPTION 'new workspace has no activity timestamp';
    END IF;

    FOREACH operation IN ARRAY ARRAY[
        'UPDATE personal_storage SET name=''Renamed'' WHERE id=$1',
        'INSERT INTO workspace_folder VALUES ($1,''folder'')',
        'UPDATE workspace_folder SET path=''renamed'' WHERE storage_id=$1',
        'INSERT INTO workspace_file(storage_id,path,blob,size_bytes) VALUES ($1,''test.txt'',gen_random_uuid(),1)',
        'UPDATE workspace_file SET blob=gen_random_uuid() WHERE storage_id=$1',
        'DELETE FROM workspace_file WHERE storage_id=$1',
        'DELETE FROM workspace_folder WHERE storage_id=$1',
        'INSERT INTO workspace_share VALUES ($1,''activity-member'',''editor'')',
        'UPDATE workspace_share SET role=''viewer'' WHERE storage_id=$1',
        'DELETE FROM workspace_share WHERE storage_id=$1',
        'INSERT INTO analysis_session(owner_id,storage_id,title) VALUES (''activity-test'',$1,''Conversation'')',
        'UPDATE analysis_session SET title=''Renamed conversation'' WHERE storage_id=$1',
        'SELECT submit_analysis(owner_id,id,gen_random_uuid(),''Analyze'') FROM analysis_session WHERE storage_id=$1',
        'UPDATE analysis_run SET status=''succeeded'' WHERE storage_id=$1',
        'INSERT INTO publication(owner_id,source_session,report,storage_id)
            SELECT owner_id,id,''{}''::jsonb,storage_id FROM analysis_session WHERE storage_id=$1',
        'UPDATE publication SET readers=ARRAY[''activity-member''] WHERE storage_id=$1',
        'DELETE FROM publication WHERE storage_id=$1'
    ] LOOP
        UPDATE workspace_activity SET last_active_at=old_activity WHERE storage_id=storage;
        SET CONSTRAINTS ALL DEFERRED;
        EXECUTE operation USING storage;
        IF (SELECT last_active_at FROM workspace_activity WHERE storage_id=storage)<>old_activity THEN
            RAISE EXCEPTION 'activity advanced before the transaction acquired all its locks for %', operation;
        END IF;
        SET CONSTRAINTS ALL IMMEDIATE;
        IF (SELECT last_active_at FROM workspace_activity WHERE storage_id=storage)<=old_activity THEN
            RAISE EXCEPTION 'activity did not advance for %', operation;
        END IF;
    END LOOP;

    UPDATE workspace_activity SET last_active_at=old_activity WHERE storage_id=storage;
    UPDATE personal_storage SET name=name WHERE id=storage;
    UPDATE analysis_session SET expires_at=expires_at+interval '1 hour' WHERE storage_id=storage;
    UPDATE analysis_run SET job_uid='job' WHERE storage_id=storage;
    IF (SELECT last_active_at FROM workspace_activity WHERE storage_id=storage)<>old_activity THEN
        RAISE EXCEPTION 'no-op rename or background bookkeeping advanced activity';
    END IF;

    IF (advance_workspace_activity(storage)>old_activity) IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'an explicit activity update did not advance the timestamp';
    END IF;
    IF advance_workspace_activity(storage) IS NOT NULL THEN
        RAISE EXCEPTION 'activity advanced twice for the same statement timestamp';
    END IF;

    INSERT INTO workspace_folder VALUES (storage,'cascade-test');
    DELETE FROM personal_storage WHERE id=storage;
    IF EXISTS (SELECT 1 FROM workspace_activity WHERE storage_id=storage) THEN
        RAISE EXCEPTION 'deleted workspace retained an activity row';
    END IF;
END;
$$;

ROLLBACK;
