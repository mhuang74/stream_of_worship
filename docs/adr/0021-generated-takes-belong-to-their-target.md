# Generated takes belong to their target

One Junction, Songset Intro, or Songset Outro owns each generated take. Duplicates start with generated audio off so that selecting and deleting takes in one target cannot change another target’s audio. Existing renders retain their own audio snapshots.

Deploy the write-path checks before running the one-time repair. From the webapp directory, run `pnpm exec tsx --conditions=react-server scripts/repair-borrowed-takes.ts` against the intended database to review the counts. Add `--apply` to clear borrowed selections. Repeat the dry run to verify that both counts are zero.
