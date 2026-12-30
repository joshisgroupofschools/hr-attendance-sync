# Attendance sync

Reads staff attendance from SchoolKnot (read only) and sends it to a private importer.

This repository is public. It must never contain staff data, screenshots, credentials,
Sheet IDs or application links. Credentials and the importer URL are stored in GitHub
Actions secrets. Runs create no artifacts and log no staff data.

    python -m unittest discover -s tests
