-- Migration 007: Dedicated college-football PBP intelligence vocabulary.
-- PBP aliases are context-scoped; roster aliases are never fallback matches.

INSERT INTO knowledge_concepts (knowledge_key, display_name, category, description)
VALUES
    ('quarter', 'Quarter', 'play_by_play', 'Game quarter or period for a source event.'),
    ('clock', 'Game Clock', 'play_by_play', 'Game clock value associated with a source event.'),
    ('down', 'Down', 'play_by_play', 'Down number for a scrimmage play.'),
    ('distance', 'Distance to Gain', 'play_by_play', 'Yards or goal-to-go distance required for a first down.'),
    ('yardline', 'Field Position', 'play_by_play', 'Source field-position or yard-line notation.'),
    ('description', 'Play Description', 'play_by_play', 'Original narrative description of a play or event.'),
    ('result', 'Play Result', 'play_by_play', 'Outcome or result label for a play.'),
    ('yards_gained', 'Yards Gained', 'play_by_play', 'Net yards gained or lost on the event.'),
    ('possession_team_name', 'Possession Team', 'play_by_play', 'Team identified as possessing the ball for an event.'),
    ('play_type', 'Play Type', 'play_by_play', 'Football action classification such as run, pass, punt, or kickoff.'),
    ('event_type', 'Event Type', 'play_by_play', 'Canonical category for a play or timeline event.'),
    ('source_sequence', 'Source Sequence', 'play_by_play', 'Source-provided sequence or play number.'),
    ('source_event_id', 'Source Event ID', 'play_by_play', 'Provider event identifier retained as provenance.')
ON CONFLICT (knowledge_key) DO NOTHING;

INSERT INTO knowledge_aliases (concept_id, alias, normalized_alias, context)
SELECT c.id, a.alias, lower(trim(a.alias)),
       'college_football_pbp'
FROM (VALUES
    ('quarter', 'Qtr'), ('quarter', 'Quarter'), ('quarter', 'Period'),
    ('clock', 'Time'), ('clock', 'Game Time'), ('clock', 'Clock'), ('clock', 'Game Clock'),
    ('down', 'Down'), ('distance', 'Distance'), ('distance', 'To Go'), ('distance', 'Yards to Go'),
    ('yardline', 'Spot'), ('yardline', 'Field Position'), ('yardline', 'Yard Line'),
    ('yardline', 'Ball On'), ('yardline', 'Location'),
    ('description', 'Play'), ('description', 'Description'), ('description', 'Play Description'),
    ('result', 'Result'), ('yards_gained', 'Yards'), ('yards_gained', 'Yards Gained'), ('yards_gained', 'Gain'),
    ('possession_team_name', 'Team'), ('possession_team_name', 'Team Name'),
    ('possession_team_name', 'Offense'), ('possession_team_name', 'Offensive Team'),
    ('possession_team_name', 'Possession'), ('possession_team_name', 'Possession Team'),
    ('play_type', 'Play Type'), ('event_type', 'Type'),
    ('source_sequence', 'Sequence'), ('source_sequence', 'Play Number'),
    ('source_event_id', 'Event ID')
) AS a(knowledge_key, alias)
JOIN knowledge_concepts c ON c.knowledge_key = a.knowledge_key
WHERE NOT EXISTS (
    SELECT 1 FROM knowledge_aliases existing
    WHERE existing.concept_id = c.id
      AND existing.normalized_alias = lower(trim(a.alias))
      AND existing.context = 'college_football_pbp'
);

CREATE INDEX IF NOT EXISTS idx_knowledge_aliases_context_label
    ON knowledge_aliases(context, normalized_alias, status);
