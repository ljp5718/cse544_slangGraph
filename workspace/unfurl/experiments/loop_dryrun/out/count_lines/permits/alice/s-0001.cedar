@unfurl("answer")
@session("s-0001")
@where("count_lines.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"count_lines" &&
  resource.selector == "/home/alice/notes.txt"
};
@unfurl("answer")
@session("s-0001")
@where("count_lines.py:5")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"count_lines" &&
  resource.selector == "/srv/stats/lines.txt"
};
