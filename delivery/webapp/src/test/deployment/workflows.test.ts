import { describe, it, expect } from "vitest";
import * as fs from "fs";
import * as path from "path";
import * as yaml from "js-yaml";

const WEBAPP_ROOT = path.resolve(__dirname, "../../../");
const REPO_ROOT = path.resolve(WEBAPP_ROOT, "../..");
const CI_WORKFLOW_PATH = path.join(REPO_ROOT, ".github", "workflows", "ci.yml");
const DEPLOY_WORKFLOW_PATH = path.join(REPO_ROOT, ".github", "workflows", "deploy.yml");

function loadWorkflow(filePath: string): Record<string, unknown> {
  const raw = fs.readFileSync(filePath, "utf-8");
  return yaml.load(raw) as Record<string, unknown>;
}

describe("CI workflow", () => {
  it("exists at .github/workflows/ci.yml", () => {
    expect(fs.existsSync(CI_WORKFLOW_PATH)).toBe(true);
  });

  it("is valid YAML", () => {
    expect(() => loadWorkflow(CI_WORKFLOW_PATH)).not.toThrow();
  });

  it("triggers on pull_request to main", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const on = workflow.on as Record<string, unknown>;
    expect(on.pull_request).toBeDefined();
    const pr = on.pull_request as { branches: string[] };
    expect(pr.branches).toContain("main");
  });

  it("has webapp-lint-and-test job", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, unknown>;
    expect(jobs["webapp-lint-and-test"]).toBeDefined();
  });

  it("has render-worker-test job", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, unknown>;
    expect(jobs["render-worker-test"]).toBeDefined();
  });

  it("webapp job runs pnpm lint", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["webapp-lint-and-test"].steps as Array<{ run?: string }>;
    const lintStep = steps.find((s) => s.run?.includes("pnpm lint"));
    expect(lintStep).toBeDefined();
  });

  it("webapp job runs pnpm test", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["webapp-lint-and-test"].steps as Array<{ run?: string }>;
    const testStep = steps.find((s) => s.run?.includes("pnpm test"));
    expect(testStep).toBeDefined();
  });

  it("render-worker job runs pytest", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["render-worker-test"].steps as Array<{ run?: string }>;
    const testStep = steps.find((s) => s.run?.includes("pytest"));
    expect(testStep).toBeDefined();
  });

  it("uses paths filter for delivery/webapp and render-worker", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const on = workflow.on as Record<string, unknown>;
    const pr = on.pull_request as { paths: string[] };
    expect(pr.paths).toEqual(
      expect.arrayContaining(["delivery/webapp/**", "delivery/render-worker/**"]),
    );
  });

  it("webapp job defines a Postgres service", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const services = jobs["webapp-lint-and-test"].services as Record<string, unknown>;
    expect(services["postgres"]).toBeDefined();
  });

  it("webapp job uses a pgvector-capable image", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const services = jobs["webapp-lint-and-test"].services as Record<string, Record<string, unknown>>;
    const postgres = services["postgres"] as Record<string, unknown>;
    expect(postgres.image).toContain("pgvector");
  });

  it("webapp job Postgres service has expected environment variables", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const services = jobs["webapp-lint-and-test"].services as Record<string, Record<string, unknown>>;
    const postgres = services["postgres"] as Record<string, unknown>;
    const env = postgres.env as Record<string, string>;
    expect(env.POSTGRES_USER).toBe("sow");
    expect(env.POSTGRES_PASSWORD).toBe("sow");
    expect(env.POSTGRES_DB).toBe("sow_test");
  });

  it("webapp job runs drizzle-kit migrate with SOW_DATABASE_URL", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["webapp-lint-and-test"].steps as Array<{ run?: string }>;
    const migrateStep = steps.find((s) => s.run?.includes("drizzle-kit migrate"));
    expect(migrateStep).toBeDefined();
    expect(migrateStep!.run).toContain("SOW_DATABASE_URL");
  });

  it("webapp job runs pnpm test:postgres-smoke with SOW_DATABASE_URL", () => {
    const workflow = loadWorkflow(CI_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["webapp-lint-and-test"].steps as Array<{ run?: string }>;
    const smokeStep = steps.find((s) => s.run?.includes("test:postgres-smoke"));
    expect(smokeStep).toBeDefined();
    expect(smokeStep!.run).toContain("SOW_DATABASE_URL");
  });
});

describe("Deploy workflow", () => {
  it("exists at .github/workflows/deploy.yml", () => {
    expect(fs.existsSync(DEPLOY_WORKFLOW_PATH)).toBe(true);
  });

  it("is valid YAML", () => {
    expect(() => loadWorkflow(DEPLOY_WORKFLOW_PATH)).not.toThrow();
  });

  it("triggers on push to main", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const on = workflow.on as Record<string, unknown>;
    expect(on.push).toBeDefined();
    const push = on.push as { branches: string[] };
    expect(push.branches).toContain("main");
  });

  it("has migrate-db job", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, unknown>;
    expect(jobs["migrate-db"]).toBeDefined();
  });

  it("has deploy-render-worker job", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, unknown>;
    expect(jobs["deploy-render-worker"]).toBeDefined();
  });

  it("has detect-changes job", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, unknown>;
    expect(jobs["detect-changes"]).toBeDefined();
  });

  it("migrates before either deployable and never skips worker-only pushes", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    expect(jobs["migrate-db"].needs).toBe("detect-changes");
    expect(jobs["migrate-db"].if).toBe(
      "needs.detect-changes.outputs.webapp == 'true' || needs.detect-changes.outputs.render-worker == 'true'",
    );
    expect(jobs["publish-render-image"].needs).toEqual(["detect-changes", "migrate-db"]);
    expect(jobs["deploy-render-worker"].needs).toBe("publish-render-image");
    expect(jobs["release-standard-glue"].needs).toBe("migrate-db");
  });

  it("uses paths filter for delivery/webapp and render-worker", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const on = workflow.on as Record<string, unknown>;
    const push = on.push as { paths: string[] };
    expect(push.paths).toEqual(
      expect.arrayContaining(["delivery/webapp/**", "delivery/changelog/**", "delivery/render-worker/**"]),
    );
  });

  it("triggers Vercel after migrations and the separate render deployment", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const webapp = jobs["deploy-webapp"];
    expect(webapp.needs).toEqual(["migrate-db", "deploy-render-worker"]);
    expect(webapp.if).toContain("needs.migrate-db.result == 'success'");
    expect(webapp.if).toContain("needs.deploy-render-worker.result == 'success'");
    const steps = webapp.steps as Array<{ run?: string; name?: string }>;
    const deployStep = steps.find(
      (s) => s.run?.includes("curl") && s.run?.includes("VERCEL_DEPLOY_HOOK_URL"),
    );
    expect(deployStep).toBeDefined();
  });

  it("deploy-webapp references VERCEL_DEPLOY_HOOK_URL secret", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["deploy-webapp"].steps as Array<Record<string, unknown>>;
    const raw = JSON.stringify(steps);
    expect(raw).toContain("secrets.VERCEL_DEPLOY_HOOK_URL");
  });

  it("migrate-db runs DB migration step", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["migrate-db"].steps as Array<{ run?: string; name?: string }>;
    const migrateStep = steps.find(
      (s) => s.run?.includes("scripts/migrate.ts") || s.name?.toLowerCase().includes("migrate"),
    );
    expect(migrateStep).toBeDefined();
  });

  it("migrate-db references SOW_DATABASE_URL secret for schema push", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["migrate-db"].steps as Array<Record<string, unknown>>;
    const raw = JSON.stringify(steps);
    expect(raw).toContain("secrets.SOW_DATABASE_URL");
  });

  it("the shared image publisher uses AWS ECR login", () => {
    const workflow = loadWorkflow(path.join(REPO_ROOT, ".github/workflows/publish-render-image.yml"));
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs.publish.steps as Array<{ uses?: string }>;
    const ecrStep = steps.find((s) => s.uses?.includes("amazon-ecr-login"));
    expect(ecrStep).toBeDefined();
  });

  it("deploy-render-worker references SOW_AWS_ACCESS_KEY_ID secret", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["deploy-render-worker"].steps as Array<Record<string, unknown>>;
    const raw = JSON.stringify(steps);
    expect(raw).toContain("secrets.SOW_AWS_ACCESS_KEY_ID");
  });

  it("deploy-render-worker references SOW_AWS_SECRET_ACCESS_KEY secret", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["deploy-render-worker"].steps as Array<Record<string, unknown>>;
    const raw = JSON.stringify(steps);
    expect(raw).toContain("secrets.SOW_AWS_SECRET_ACCESS_KEY");
  });

  it("deploy-render-worker updates Lambda function", () => {
    const workflow = loadWorkflow(DEPLOY_WORKFLOW_PATH);
    const jobs = workflow.jobs as Record<string, Record<string, unknown>>;
    const steps = jobs["deploy-render-worker"].steps as Array<{ run?: string }>;
    const lambdaStep = steps.find((s) => s.run?.includes("lambda update-function-code"));
    expect(lambdaStep).toBeDefined();
  });
});

describe("Changelog workflow", () => {
  it("keeps an open draft stable and requests a write token only for validated entries", () => {
    const workflow = loadWorkflow(path.join(REPO_ROOT, ".github", "workflows", "changelog.yml"));
    const jobs = workflow.jobs as Record<string, { if: string; steps: Array<Record<string, string>> }>;
    expect(jobs.draft.if).toContain("refs/heads/main");
    const steps = jobs.draft.steps;
    expect(steps.find((step) => step.id === "existing")?.run).toContain("gh pr list");
    expect(steps.find((step) => step.id === "draft")?.if).toBe("steps.existing.outputs.skip != 'true'");
    expect(steps.find((step) => step.id === "app")?.if).toBe("steps.draft.outputs.ready == 'true'");
  });
});

describe("Standard Glue release workflow", () => {
  const load = (file: string) => loadWorkflow(path.join(REPO_ROOT, ".github/workflows", file));

  it("coordinates migration, image publication, and periodic reconciliation", () => {
    const deploy = load("deploy.yml").jobs as Record<string, Record<string, unknown>>;
    const gpu = load("build-simdps-worker.yml").jobs as Record<string, Record<string, unknown>>;
    const release = load("release-standard-glue.yml");
    expect(deploy["release-standard-glue"].needs).toBe("migrate-db");
    expect(gpu["release-standard-glue"].needs).toBe("publish");
    expect(deploy["release-standard-glue"].uses).toBe(gpu["release-standard-glue"].uses);
    expect(release.on).toMatchObject({ schedule: [{ cron: "*/15 * * * *" }] });
  });

  it("serializes reconciliation, seeding and promotion behind main-only deployment environments", () => {
    const jobs = load("run-standard-glue-release.yml").jobs as Record<string, Record<string, unknown>>;
    const job = jobs.coordinate;
    expect(job.if).toBe("github.ref == 'refs/heads/main'");
    expect(job.environment).toContain("glue-release-production");
    expect(job.concurrency).toMatchObject({ group: "standard-glue-promotion", "cancel-in-progress": false });
  });

  it("admin Modal dispatch is main-only and uses dedicated environment credentials", () => {
    const admin = load("deploy-modal-admin.yml");
    const jobs = admin.jobs as Record<string, Record<string, unknown>>;
    expect(Object.keys(admin.on as object)).toEqual(["workflow_dispatch"]);
    expect(jobs.deploy).toMatchObject({
      if: "github.ref == 'refs/heads/main'",
      environment: "modal-admin-main",
      concurrency: { group: "deploy-modal-admin-main", "cancel-in-progress": false },
    });
    const steps = JSON.stringify(jobs.deploy.steps);
    for (const entry of ["modal==1.6.2", "modal deploy --env main", "MODAL_ADMIN_TOKEN_ID"]) {
      expect(steps).toContain(entry);
    }
  });
});
