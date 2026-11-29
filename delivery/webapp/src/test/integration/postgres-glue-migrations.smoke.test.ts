import { randomUUID } from "node:crypto";
import { readMigrationFiles } from "drizzle-orm/migrator";
import postgres from "postgres";
import { expect, it } from "vitest";

it("numbers legacy Glue versions through expansion and contraction", async () => {
  const databaseUrl = process.env.SOW_DATABASE_URL;
  if (!databaseUrl) throw new Error("SOW_DATABASE_URL is required for Postgres smoke tests");

  const admin = postgres(databaseUrl, { max: 1 });
  const databaseName = `sow_glue_migration_${randomUUID().replaceAll("-", "")}`;
  const scratchUrl = new URL(databaseUrl);
  scratchUrl.pathname = `/${databaseName}`;
  const scratch = postgres(scratchUrl.toString(), { max: 1, onnotice: () => {} });
  try {
    await admin`create database ${admin(databaseName)}`;
    const migrations = readMigrationFiles({ migrationsFolder: "./drizzle" });
    async function applyMigration(migration: (typeof migrations)[number]) {
      await scratch.begin(async (tx) => {
        for (const statement of migration.sql) await tx.unsafe(statement);
      });
    }
    for (const migration of migrations.slice(0, 33)) await applyMigration(migration);

    const [{ id: owner }] = await scratch`
      insert into "user" (name, email)
      values ('Migration fixture', 'glue-migration@example.test') returning id
    `;
    await scratch`insert into songs (id, title, source_url, scraped_at)
      values ('song', 'Migration fixture', 'https://example.test/song', '2026-11-23')`;
    await scratch`insert into songsets (id, user_id, name)
      values ('set', ${owner}, 'Legacy'), ('other-set', ${owner}, 'Expansion window')`;
    await scratch`insert into songset_items (id, songset_id, song_id, position)
      values ('first', 'set', 'song', 0), ('last', 'set', 'song', 1)`;

    async function insertLegacyJobs(includeExpansionRows = false) {
      const targets = includeExpansionRows
        ? [
            { id: 7, songset: "set", target: "intro", from_id: null, to_id: null, boundary: "first" },
            { id: 8, songset: "other-set", target: "outro", from_id: null, to_id: null, boundary: null },
          ]
        : [
            { id: 2, songset: "set", target: "junction", from_id: "first", to_id: "last", boundary: null },
            { id: 1, songset: "set", target: "junction", from_id: "first", to_id: "last", boundary: null },
            { id: 4, songset: "set", target: "intro", from_id: null, to_id: null, boundary: "first" },
            { id: 3, songset: "set", target: "intro", from_id: null, to_id: null, boundary: "orphan" },
            { id: 6, songset: "set", target: "outro", from_id: null, to_id: null, boundary: "last" },
            { id: 5, songset: "set", target: "outro", from_id: null, to_id: null, boundary: "last" },
          ];
      await scratch`
        insert into glue_jobs (
          id, user_id, songset_id, target, from_item_id, to_item_id, boundary_item_id,
          client_request_id, take_mode, descriptor_key, descriptor_json,
          expected_from_updated_at, expected_to_updated_at, phase, active, dispatch_state,
          attempt_id, pending_take_id, take_ordinal, seed, created_at
        )
        select lpad(id::text, 32, '0')::uuid, ${owner}, songset, target,
          from_id, to_id, boundary, gen_random_uuid(), 'new-take', 'descriptor', '{}',
          '2026-11-23', '2026-11-23', 'failed', false, 'dispatched',
          gen_random_uuid(), gen_random_uuid(), id, 42, '2026-11-23'
        from jsonb_to_recordset(${scratch.json(targets)})
          as row(id integer, songset text, target text, from_id text, to_id text, boundary text)
      `;
    }

    const readVersions = () => scratch`
      select target, take_ordinal, version_number, boundary_item_id
      from glue_jobs order by id
    `;
    await insertLegacyJobs();
    await applyMigration(migrations[33]);
    const expanded = await readVersions();
    expect(expanded.map((row) => row.version_number)).toEqual([1, 2, 1, 2, 1, 2]);
    expect(expanded[2]).toMatchObject({ target: "intro", boundary_item_id: null });
    await expect(scratch`update glue_jobs set version_number = 1 where take_ordinal = 2`)
      .rejects.toMatchObject({ code: "23505", constraint_name: "uq_glue_jobs_version" });

    await insertLegacyJobs(true);
    await applyMigration(migrations[34]);
    expect((await readVersions()).map((row) => row.version_number)).toEqual([
      1, 2, 1, 2, 1, 2, 3, 1,
    ]);
    await expect(scratch`update glue_jobs set version_number = null where take_ordinal = 1`)
      .rejects.toMatchObject({ code: "23502" });
  } finally {
    await scratch.end();
    await admin`drop database if exists ${admin(databaseName)}`.finally(() => admin.end());
  }
}, 30_000);
