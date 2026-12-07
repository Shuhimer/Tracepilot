BEGIN;

-- Which of a turn's suggestions a note came from, so an edited suggestion is
-- recognized as saved and a repeated submission does not save it twice.
ALTER TABLE memory_note ADD COLUMN source_suggestion smallint
    CHECK (source_suggestion BETWEEN 0 AND 4);
-- Notes saved earlier were matched to suggestions by their unchanged text.
UPDATE memory_note m SET source_suggestion=s.position-1
FROM analysis_run r, jsonb_array_elements_text(r.interaction->'memory_suggestions') WITH ORDINALITY s(body,position)
WHERE r.id=m.source_run_id AND s.body=m.body AND s.position<=5;
CREATE UNIQUE INDEX memory_note_suggestion ON memory_note(author_id, source_run_id, source_suggestion)
    WHERE source_run_id IS NOT NULL AND source_suggestion IS NOT NULL;

COMMIT;
