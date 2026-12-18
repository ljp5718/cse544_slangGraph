@unfurl("answer")
@session("s-0001")
@where("export_report.py:3")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"export_report" &&
  resource.selector == "/srv/templates/header.txt"
};
@unfurl("answer")
@session("s-0001")
@where("export_report.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"env::read",
  resource
) when {
  context.tool == slangGraph::Tool::"export_report" &&
  resource.selector == "REPORT_STYLE"
};
@unfurl("answer")
@session("s-0001")
@where("export_report.py:8")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"export_report" &&
  resource.selector == "/srv/reports/q3.txt"
};
