# A test workflow. nixidae renders it to
# `.github/workflows/nanopynix-schedule.yml`, with nanopynix as the working
# directory of every step. nixidae/nixidae#4.
{
  repo ? import ../../. { },
}:
let
  workflow = import ./lib.nix { inherit repo; };
  inherit (workflow) cases;

  # **A dispatch tests the branch that it names, and a scheduled run tests
  # `main`.** `github.ref_name` is the default branch on a scheduled run, and
  # the default branch of nixidae is `main`.
  #
  # A dispatch needs the other half. `select` lets you run one job of this
  # workflow, and a checkout of `main` then builds code that the job under
  # test does not have.
  ref = "\${{ github.ref_name }}";
in
workflow.evalWorkflow {
  name = "On schedule";
  run-name = cases.runName;
  on = {
    schedule = [ { cron = "17 3 * * *"; } ];
    workflow_dispatch.inputs = cases.inputs;
  };
  jobs =
    cases.jobs
    // workflow.mkMatrixTestJobs { inherit ref; }
    // {
      static-checks = cases.forGroup "static-checks" (workflow.mkStaticChecksJob { inherit ref; });
    };
}
