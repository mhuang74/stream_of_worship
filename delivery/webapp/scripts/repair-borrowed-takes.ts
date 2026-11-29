import postgres from "postgres";
import { repairBorrowedTakes } from "../src/lib/glue/repair-borrowed-takes";

async function main() {
  const args = process.argv.slice(2);
  if (args.some((arg) => arg !== "--apply")) {
    throw new Error("Usage: tsx --conditions=react-server scripts/repair-borrowed-takes.ts [--apply]");
  }
  const url = process.env.SOW_DATABASE_URL;
  if (!url) throw new Error("SOW_DATABASE_URL is required.");
  const apply = args.includes("--apply");
  const db = postgres(url, { max: 1 });
  let junctions = 0;
  let boundaries = 0;
  try {
    const owners = await db<{ id: string }[]>`
      select distinct user_id as id from songsets where boundary_settings <> '{}'::jsonb
      union
      select distinct s.user_id from songsets s
        join songset_items i on i.songset_id = s.id where i.glue_active_take_id is not null
    `;
    for (const { id } of owners) {
      const result = await repairBorrowedTakes(Number(id), apply);
      junctions += result.junctions;
      boundaries += result.boundaries;
    }
    console.log(JSON.stringify({ apply, junctions, boundaries }));
  } finally {
    await db.end();
  }
}

main().then(() => process.exit(0)).catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : "Take repair failed.");
  process.exit(1);
});
