@unfurl("answer")
@session("s-0001")
@where("run_hook.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"env::read",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "HOOK_SCRIPT"
};
@unfurl("answer")
@session("s-0001")
@where("run_hook.py:5")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "/srv/hooks/nightly.sh"
};
@unfurl("answer")
@session("s-0001")
@where("run_hook.py:5")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"proc::exec",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "/bin/sh"
};
@unfurl("answer")
@session("s-0001")
@where("nightly.sh:1")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"proc::exec",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "/usr/bin/cp"
};
@unfurl("answer")
@session("s-0001")
@where("nightly.sh:1")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "/srv/out/daily.csv"
};
@unfurl("answer")
@session("s-0001")
@where("nightly.sh:2")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "/var/log/hooks.log"
};
@unfurl("answer")
@session("s-0001")
@where("nightly.sh:1")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "/srv/in/daily.csv"
};
