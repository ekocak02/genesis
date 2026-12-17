# Finish an interrupted local import

Prefer a new, empty receiving directory. Use a trusted private local workspace, a
trusted temporary directory and an independently verified source package. Stop
other writers. Keep all imported material inert until the receiving application
has verified its source, contents and permissions.

If a process stopped during import, preserve the workspace, including hidden
files. From that same workspace, supply the original bundle again.

```sh
python3 -m genesis_core recover /absolute/path/to/bundle --json
python3 -m genesis_core resume JOB --json
```

Use the returned ID for JOB. Check the card, revision, selected files and evidence
states. Evidence omitted from an export can still be missing. A successful
recovery grants no authority.

## What recovery checks

* The importer rechecks the manifest and every selected file. A private
  `.genesis/import-JOB.json` journal binds the manifest fingerprint to the
  workspace and database file identities. Preserve the original filesystem.
  Checksums detect accidental changes. They provide no authentication.
* Files become visible individually. The importer records a staged file before
  creating its destination hard link. If interrupted around that link, recovery
  checks the inode, metadata, link count and content, completes a missing link
  when safe and removes only the internal staging name. It validates completed
  files and requires all unstarted destinations to be unused. Existing copies
  with matching bytes do not qualify.
* The card becomes visible at SQLite commit after all selected files pass
  verification. Before that point, reads of a new, empty database may report
  an unsupported schema. Existing committed cards remain independent.
* If interrupted after commit but before cleanup, recovery requires the exact
  stored card and all completed files. It then closes the journal without
  rewriting the card. A later recovery without a journal is refused. If
  recovery itself stops, preserve the workspace and repeat the same checks.

## When to stop

On a missing, invalid or mismatched journal, a changed or missing completed
file, a conflict or an unexpected card, keep dependent actions blocked. Preserve
the failed workspace for inspection. Verify the source independently and import
to a separate empty workspace if needed. Never delete a conflicting destination
or reconstruct the journal from package data.

This protocol covers process interruption with a trusted local filesystem and
cooperating writers. It does not promise atomic visibility of the file tree,
power-loss durability or protection from a hostile process modifying private
state. Abrupt termination can leave unrecorded scratch files. Recovery does not
scan for or delete them. Ordinary exceptions during a fresh import still roll
back that invocation's unchanged outputs. Recovery leaves published files in
place on failure.
