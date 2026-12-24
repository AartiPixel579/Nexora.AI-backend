# 0034 - Deleted knowledge can be restored for 30 days

- **Status:** Accepted (Aarti, 2026-12-24)
- **Date:** 2026-12-24
- **Applies to:** core-service (knowledge, bell), ingestion-worker, dashboard; contracts
  `core.yaml`, `docs/contracts/celery-tasks.md`
- **Changes:** 0027 (delete: the worker removed chunks **and files**, nothing could come back)

## Context
A delete could not be undone: after approval the worker removed the chunks and the stored
files. People delete the wrong source, or need an old price list again a week later.

## Decision
1. **Deleting keeps the original.** After an approved delete the source is `deleting`: the
   chatbot stops using it at once (chat's search view hides it) and the worker removes its
   chunks and the files made from it (crawled pages, extracted text) but **keeps
   `originals/`** (uploaded documents; a website keeps its address). Then it is `deleted`
   with `deleted_at` and `removed_after` = deleted_at + 30 days (`KNOWLEDGE_RESTORE_DAYS`).
2. **Restoring = reading again.** A deleted source can be restored until `removed_after`:
   - like deleting, a request with a reason: `kind: "undelete"`; editors ask, owners and
     admins approve (and can ask and approve themselves);
   - it comes back as a **new version** (recorded with `restored_from`), copied from the
     version that was live when it was deleted, else the newest; status `approved` and read
     again if it was live (documents from their kept file; **websites from the site as it is
     now**), otherwise `pending` (it was never approved);
   - not while it is still `deleting`, not after `removed_after`, not if the file is gone.
3. **Removed for good after 30 days.** A daily core job (`python manage.py
   remove_deleted_sources`, Railway cron) sends `ingestion.purge_source` for deleted sources
   whose `removed_after` has passed (core's clock decides); the worker checks core first that
   the source is still `deleted` (a restored source is never touched), removes every file, then calls `POST /internal/v1/knowledge-sources/{id}/purged`
   and core deletes the row with its versions and requests. The audit log keeps
   `knowledge_source.deleted`, `.undeleted` and `.removed`.
4. **Messages.** The delete dialog says it can be restored for 30 days and is then removed
   permanently; the deleted row shows "Restore until <date>"; the bell tells whoever asked for
   the delete until when it can be restored, and reminds owners, admins and that person 3
   days before removal (`source_removal_soon`).
5. **Worker job order (with Kiran's worker fix).** The worker orders jobs by their approval
   time (`approved_at` from core), not by version number, and stores core's `deleted_at` with
   the deleted mark: **a job approved after the delete clears the mark; jobs approved before
   it stay refused.** An approved restore is exactly such a job. The same rule fixes "make an
   older version live" (0027), whose lower version number was refused as outdated.
6. **Sources deleted before 0034** lost their files then: they show "cannot be restored"
   (`can_restore: false`) and get a removal date 30 days after the first daily run.
7. **Plan limits.** A deleted source does not count toward knowledge limits. There are no
   knowledge limits yet; when plans get them, a restore that would go over the limit is
   refused with a message (asking for more is part of subscriptions, later).

## Consequences
- Contracts: `KnowledgeSource` gets `deleted_at`, `removed_after`, `can_restore`; request kind
  `undelete`; internal `POST .../purged`; bell kind `source_removal_soon`; worker task
  `ingestion.purge_source`, and `ingestion.delete_source` keeps originals.
- New Railway cron service on core: `python manage.py remove_deleted_sources`, daily.
- A restored website can differ from what was deleted (it is read from the live site).
- Restoring costs the same AI processing as adding the source again.
