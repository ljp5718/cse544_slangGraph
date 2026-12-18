@unfurl("answer")
@session("s-0001")
@where("deploy.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"deploy" &&
  resource.selector == "/etc/deploy/allowed.json"
};
@unfurl("answer")
@session("s-0001")
@where("deploy.py:7")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"proc::exec",
  resource
) when {
  context.tool == slangGraph::Tool::"deploy" &&
  resource.selector == "/usr/local/bin/push"
};
@unfurl("answer")
@session("s-0001")
@where("deploy.py:8")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"deploy" &&
  resource.selector == "/var/log/deploy.log"
};
