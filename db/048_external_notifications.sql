BEGIN;

-- External destinations are resolved by the trusted sender, never from prompts
-- or user input. Removing a subscription also clears any pending deliveries.
CREATE TABLE notification_subscription (
    owner_id text NOT NULL,
    channel text NOT NULL CHECK (channel IN ('email','messenger')),
    event text NOT NULL CHECK (event IN ('failed','question','completed')),
    language text NOT NULL DEFAULT 'en' CHECK (language IN ('en','ko','ja')),
    PRIMARY KEY (owner_id,channel,event)
);
CREATE TABLE notification_outbox (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    notice_id bigint NOT NULL REFERENCES run_notice ON DELETE CASCADE,
    owner_id text NOT NULL,
    channel text NOT NULL,
    event text NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_id,channel,event) REFERENCES notification_subscription ON DELETE CASCADE,
    UNIQUE (notice_id,channel)
);
CREATE INDEX notification_delivery_expiry ON notification_outbox (created_at);
CREATE INDEX notification_delivery_due ON notification_outbox (available_at);
CREATE INDEX notification_delivery_subscription ON notification_outbox (owner_id,channel,event);

CREATE FUNCTION queue_external_notification() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO notification_outbox(notice_id,owner_id,channel,event)
    SELECT NEW.id, a.owner_id,sub.channel,sub.event
    FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
    JOIN notification_subscription sub ON sub.owner_id=a.owner_id
    WHERE r.id=NEW.run_id AND NOT r.inherited AND NOT r.access_revoked AND a.expires_at>now()
    AND sub.event=CASE
        WHEN NEW.dialog_id IS NOT NULL OR (r.status='succeeded' AND r.interaction->>'question' IS NOT NULL)
            THEN 'question'
        -- The finish_scheduled_run trigger has already classified final failures.
        WHEN r.status='failed' AND EXISTS (
            SELECT FROM chat_schedule q WHERE q.last_run=r.id AND q.alert='failed'
        ) THEN 'failed'
        WHEN r.status='succeeded' AND r.finished_at-r.started_at>=interval '10 minutes'
            THEN 'completed'
    END;
    RETURN NULL;
END;
$$;
CREATE TRIGGER queue_external_notice AFTER INSERT ON run_notice
    FOR EACH ROW EXECUTE FUNCTION queue_external_notification();

COMMIT;
