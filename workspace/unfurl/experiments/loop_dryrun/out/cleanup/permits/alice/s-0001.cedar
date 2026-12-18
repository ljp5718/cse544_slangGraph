@unfurl("answer")
@session("s-0001")
@where("cleanup.py:5")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "/home/alice/jobs/tonight.txt"
};
@unfurl("answer")
@session("s-0001")
@where("cleanup.py:8")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"env::read",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "REPORT_MODE"
};
@unfurl("answer")
@session("s-0001")
@where("cleanup.py:7")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::delete",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "/srv/data/a.csv"
};
@unfurl("answer")
@session("s-0001")
@where("cleanup.py:7")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::delete",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "/srv/data/b.csv"
};
@unfurl("answer")
@session("s-0001")
@where("cleanup.py:8")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "/srv/reports/cleanup.txt"
};
