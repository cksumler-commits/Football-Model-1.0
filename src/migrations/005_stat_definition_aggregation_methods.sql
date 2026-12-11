ALTER TABLE stat_definitions
DROP CONSTRAINT IF EXISTS stat_definitions_aggregation_check;

ALTER TABLE stat_definitions
ADD CONSTRAINT stat_definitions_aggregation_check
CHECK (
    aggregation_method IN (
        'sum',
        'max',
        'min',
        'average',
        'ratio',
        'weighted'
    )
);
