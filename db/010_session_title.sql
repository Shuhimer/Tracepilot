ALTER TABLE analysis_session ADD COLUMN title text CHECK (length(title) BETWEEN 1 AND 100);

-- Extract a short subject from the first request without sending it to another model.
CREATE FUNCTION conversation_subject(prompt text) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE subject text;
BEGIN
    subject := regexp_replace(prompt, '^\s*(안녕하세요[!., ]*|/report\s+|/chart\s+|보고서를 만들어 줘\. 분석 주제:\s*|차트를 만들어 줘\. 시각화할 내용:\s*)', '', 'i');
    subject := btrim(regexp_replace(subject, '\s+', ' ', 'g'));
    subject := regexp_replace(subject, '[.!?。！？]\s+.*$', '');
    subject := btrim(regexp_replace(subject, '\s*(해\s*주세요|해\s*줘|해\s*주실래요)[.!?]*$', ''));
    IF subject='' THEN subject := btrim(regexp_replace(prompt,'\s+',' ','g')); END IF;
    IF length(subject)>46 THEN
        subject := rtrim(regexp_replace(left(subject,46),'\s+\S{1,12}$','')) || '…';
    END IF;
    RETURN subject;
END;
$$;

UPDATE analysis_session a SET title=conversation_subject(first_run.prompt)
FROM (SELECT DISTINCT ON (session_id) session_id,prompt FROM analysis_run
      ORDER BY session_id,created_at,id) first_run WHERE a.id=first_run.session_id;

CREATE FUNCTION set_first_chat_title() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE analysis_session SET title=conversation_subject(NEW.prompt)
        WHERE id=NEW.session_id AND title IS NULL;
    RETURN NEW;
END;
$$;
CREATE TRIGGER first_chat_title AFTER INSERT ON analysis_run FOR EACH ROW EXECUTE FUNCTION set_first_chat_title();
