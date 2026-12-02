CREATE TABLE IF NOT EXISTS pr_tracking(
 operation TEXT PRIMARY KEY,owner TEXT NOT NULL,repository TEXT NOT NULL,pr INTEGER NOT NULL,
 issued INTEGER NOT NULL DEFAULT 0,applied INTEGER NOT NULL DEFAULT 0,head TEXT,checks TEXT NOT NULL DEFAULT '[]',
 action TEXT, UNIQUE(repository,pr));
CREATE TABLE IF NOT EXISTS pr_followups(
 operation TEXT NOT NULL,head TEXT NOT NULL,round INTEGER NOT NULL,ceiling INTEGER NOT NULL,
 state TEXT NOT NULL,started INTEGER,proof TEXT, PRIMARY KEY(operation,head),UNIQUE(operation,round));
