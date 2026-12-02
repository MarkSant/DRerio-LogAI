// Files a nightly-failure issue -- once.
//
// Every job of stress-tests.yml used to call issues.create on each red night, so a
// failure that persisted for two months left 56 identical "Nightly memory profiling
// run failed" issues behind (#576-#679), each one hiding the others. Now the first
// red night opens the issue and every later one comments on it, so the issue's
// timeline is the history of the failure and closing it means something.
//
// Called from actions/github-script after actions/checkout:
//   const fileNightlyIssue = require('./.github/scripts/file_nightly_issue.js');
//   await fileNightlyIssue({ github, context, core, title, body, labels,
//                            job: 'Flakiness Detection',
//                            suiteOutcome: process.env.SUITE_OUTCOME });
//
// suiteOutcome is `steps.<suite step>.outcome`. When the suite step never ran
// ('skipped', or '' if the job was cancelled before it), the night says nothing
// about the code: setup failed. #749 was an apt mirror killing the install three
// times, filed as "Flaky Tests Detected" with zero tests run. Such a night files
// its own setup issue instead of the job's verdict title, so the verdict issues
// keep meaning what they say.

function setupFailure({ context, job, title, labels }) {
  const runUrl = `${context.serverUrl}/${context.repo.owner}/${context.repo.repo}/actions/runs/${context.runId}`;
  return {
    title: `Nightly setup failed - ${job} (no tests ran)`,
    body:
      `## ${job}: setup failed before the suite started\n\n` +
      `**Workflow:** ${context.workflow}\n` +
      `**Run:** ${context.runNumber}\n` +
      `**Commit:** ${context.sha}\n\n` +
      `A step before the test run failed or was cancelled (system packages, Poetry, ` +
      `templates, translations), so no test ran. This is NOT evidence about the ` +
      `code; it would otherwise have been filed as "${title}". Read the first red ` +
      `step of the job log.\n\n[View workflow run](${runUrl})`,
    labels: [labels[0], 'needs-investigation'],
  };
}

module.exports = async function fileNightlyIssue(args) {
  const { github, context, core, job, suiteOutcome } = args;
  let { title, body, labels } = args;
  if (job && (suiteOutcome === 'skipped' || suiteOutcome === '')) {
    ({ title, body, labels } = setupFailure({ context, job, title, labels }));
  }
  const { owner, repo } = context.repo;

  // labels[0] narrows the listing; the exact title is what identifies the issue.
  const open = await github.paginate(github.rest.issues.listForRepo, {
    owner,
    repo,
    state: 'open',
    labels: labels[0],
    per_page: 100,
  });
  const existing = open.find((issue) => !issue.pull_request && issue.title === title);

  if (existing) {
    await github.rest.issues.createComment({
      owner,
      repo,
      issue_number: existing.number,
      body: `Failed again.\n\n${body}`,
    });
    core.info(`Commented on open issue #${existing.number} instead of opening a duplicate.`);
    return existing.number;
  }

  const created = await github.rest.issues.create({ owner, repo, title, body, labels, assignees: [] });
  core.info(`Opened issue #${created.data.number}.`);
  return created.data.number;
};
