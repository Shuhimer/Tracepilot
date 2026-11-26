ALTER TABLE personal_storage ADD COLUMN is_personal_default boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX personal_chat_space ON personal_storage(owner_id) WHERE is_personal_default;
