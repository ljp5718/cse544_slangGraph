@unfurl("answer")
@session("s-0002")
@where("summarize.py:3")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"summarize" &&
  resource.selector == "/srv/app/abc.txt"
};
@unfurl("answer")
@session("s-0002")
@where("summarize.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"env::read",
  resource
) when {
  context.tool == slangGraph::Tool::"summarize" &&
  resource.selector == "DEBUG"
};
