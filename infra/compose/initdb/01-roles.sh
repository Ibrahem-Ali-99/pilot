#!/bin/sh
# Creates databases + least-privilege roles. Runs once on an empty volume.
set -e
psql -v ON_ERROR_STOP=1 -U postgres <<SQL
CREATE ROLE pilot_owner LOGIN PASSWORD '${PILOT_PW_OWNER}';
CREATE ROLE pilot_api LOGIN PASSWORD '${PILOT_PW_API}';
CREATE ROLE pilot_worker LOGIN PASSWORD '${PILOT_PW_WORKER}';
CREATE ROLE pilot_evaluator LOGIN PASSWORD '${PILOT_PW_EVALUATOR}';
CREATE ROLE crm_app LOGIN PASSWORD '${PILOT_PW_CRM_APP}';
CREATE ROLE portal_app LOGIN PASSWORD '${PILOT_PW_PORTAL_APP}';
CREATE ROLE sandbox_admin LOGIN PASSWORD '${PILOT_PW_SANDBOX_ADMIN}';
CREATE DATABASE pilot OWNER pilot_owner;
CREATE DATABASE pilot_migtest OWNER pilot_owner;
CREATE DATABASE sandbox_crm OWNER sandbox_admin;
CREATE DATABASE sandbox_portal OWNER sandbox_admin;
REVOKE CONNECT ON DATABASE pilot, pilot_migtest, sandbox_crm, sandbox_portal FROM PUBLIC;
GRANT CONNECT ON DATABASE pilot TO pilot_owner, pilot_api, pilot_worker, pilot_evaluator;
GRANT CONNECT ON DATABASE pilot_migtest TO pilot_owner, pilot_api, pilot_worker, pilot_evaluator;
GRANT CONNECT ON DATABASE sandbox_crm TO sandbox_admin, crm_app, pilot_evaluator;
GRANT CONNECT ON DATABASE sandbox_portal TO sandbox_admin, portal_app, pilot_evaluator;
SQL
for db in pilot pilot_migtest; do
  psql -v ON_ERROR_STOP=1 -U postgres -d "$db" -c "ALTER SCHEMA public OWNER TO pilot_owner; REVOKE ALL ON SCHEMA public FROM PUBLIC;"
done
psql -v ON_ERROR_STOP=1 -U postgres -c "REVOKE CONNECT ON DATABASE postgres FROM PUBLIC; REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;"
