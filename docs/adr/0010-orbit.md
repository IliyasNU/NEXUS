# 0010. A local read-only view for ORBIT

The dashboard opens the signed-in ORBIT web app at http://localhost:8000 from
http://localhost:8787/integrations/. Both check the other window and its exact
origin. A single independent grant is rotated on connection. Only its digest and
project ID are stored in the NEXUS home, with mode 0600. The browser keeps the
grant under the current ORBIT user ID. Do not connect an untrusted application
on the ORBIT port. Anyone holding the grant can read the projection until revoked.

Only GET /orbit/v1/status accepts X-Orbit-Key. The projection includes the project
name and ID, the twenty most recently updated objective titles and IDs, states,
progress counts, active agent IDs and result branches. No descriptions, logs,
paths or access to commands. The regular API still requires the dashboard token.
Removing a project makes its grant unusable. Disconnecting revokes the grant,
including other tabs. Close any already displayed information on shared devices.

ORBIT opens /new/ and passes the draft via postMessage. Only title and description
are prefilled. Creating work still requires explicit submission in NEXUS.
Neither the draft nor either credential appears in a URL. Revisit if remote
access, multiple installations or unattended submission become requirements.
