-- "closed" is an intentional end state: the patient said goodbye. Distinct from
-- "lost", which followup.py assigns when a lead goes silent. Follow-up automation
-- nudges neither, but only "lost" means we gave up on them.
--
-- No BEGIN/COMMIT here on purpose: a new enum label cannot be used in the same
-- transaction that adds it, so keeping this statement standalone avoids a migration
-- runner that batches files hitting "unsafe use of new value of enum type".
ALTER TYPE lead_stage ADD VALUE IF NOT EXISTS 'closed';
