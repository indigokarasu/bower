# Light Scan Drift Detection

## What can go wrong

A light scan that only asks for `modifiedTime > last scan` misses a bulk move.
Moving files to another folder, by a sync, a migration tool or by hand, doesn't
have to change their `modifiedTime`, so the query returns 0 results and the scan
reports "no new files" while the Drive has been completely restructured.

## Detection that works

Do a **structural baseline check** as the first step of every light scan:

1. Query `'root' in parents and trashed = false`.
2. Compare the counts with `root_level_file_count` and `root_level_folder_count`
   in `drive_digest.json`. A `nextPageToken` where a handful of items is expected
   is already an answer.
3. If the difference exceeds the threshold (15%), abort the light scan and ask for
   a deep scan.

Only then process the `modifiedTime` query.
