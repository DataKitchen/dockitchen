-- The drain mark (Task 48): one row while `dockitchen serve drain` empties this instance before an upgrade. While it
-- is there the executor claims no new job (new jobs are still accepted and stay queued). It lives in the instance's
-- own database, so two instances on one machine drain independently; `serve drain --off` and a server start delete it.
CREATE TABLE drain_mark (
    id boolean PRIMARY KEY DEFAULT true CHECK (id),
    since timestamptz NOT NULL DEFAULT now()
);
