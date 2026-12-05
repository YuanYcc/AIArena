CREATE TABLE cost_rates (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    config jsonb NOT NULL
);
INSERT INTO cost_rates(config) VALUES ('{"slot_hour":"0","services":{}}');
