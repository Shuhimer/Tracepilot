BEGIN;
DO $$
DECLARE
    st uuid; sid uuid; key1 uuid := gen_random_uuid(); first_run uuid; second_run uuid;
BEGIN
    INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id INTO st;
    INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',st) RETURNING id INTO sid;
    first_run := submit_analysis('alice',sid,key1,'summary');
    IF first_run <> submit_analysis('alice',sid,key1,'summary') THEN RAISE EXCEPTION 'duplicate run'; END IF;
    second_run := submit_analysis('alice',sid,gen_random_uuid(),'follow-up');
    IF (SELECT count(*) FROM claim_analysis()) <> 1 THEN RAISE EXCEPTION 'claim failed'; END IF;
    IF EXISTS (SELECT FROM claim_analysis()) THEN RAISE EXCEPTION 'storage claimed twice'; END IF;
    BEGIN
        PERFORM submit_analysis('bob',sid,gen_random_uuid(),'test');
        RAISE EXCEPTION 'cross-user submission succeeded';
    EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'session unavailable' THEN RAISE; END IF;
    END;
    UPDATE analysis_session SET expires_at = now() WHERE id = sid;
    BEGIN
        PERFORM submit_analysis('alice',sid,gen_random_uuid(),'test');
        RAISE EXCEPTION 'expired session accepted';
    EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'session unavailable' THEN RAISE; END IF;
    END;
END;
$$;
ROLLBACK;
