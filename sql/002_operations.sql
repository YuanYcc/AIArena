CREATE TABLE challenger (
    season integer NOT NULL, model_id text NOT NULL REFERENCES model, ranking integer NOT NULL CHECK(ranking>0),
    PRIMARY KEY(season,model_id), UNIQUE(season,ranking)
);
CREATE TABLE protected_seat (
    season integer NOT NULL, position smallint NOT NULL CHECK(position BETWEEN 1 AND 15),
    PRIMARY KEY(season,position)
);
CREATE TABLE model_release (
    id text PRIMARY KEY, model_id text NOT NULL REFERENCES model, label text NOT NULL,
    provider_model text, activates_at timestamptz NOT NULL, season integer NOT NULL,
    waived boolean NOT NULL, status text NOT NULL DEFAULT 'scheduled'
        CHECK(status IN ('scheduled','applied','cancelled','review')),
    UNIQUE(model_id,label)
);
