-- Voice notes are transcribed to text and then flow through the agent exactly like a
-- typed message. The transcript is stored as the conversation row, tagged so staff
-- reviewing history can tell it was spoken rather than typed — and so a wrong reply
-- can be traced to a bad transcription rather than a bad classification.
--
-- No BEGIN/COMMIT: a new enum label cannot be used in the transaction that adds it.
ALTER TYPE message_type ADD VALUE IF NOT EXISTS 'voice_transcript';
