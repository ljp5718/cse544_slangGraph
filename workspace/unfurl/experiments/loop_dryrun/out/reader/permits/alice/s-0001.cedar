@unfurl("answer")
@session("s-0001")
@where("reader: exec #1")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"proc::exec",
  resource
) when {
  context.tool == slangGraph::Tool::"reader" &&
  resource.selector == "/scratch/ljp5718/slanggraph/workspace/unfurl/experiments/loop_dryrun/out/bin/reader"
};
@unfurl("answer")
@session("s-0001")
@where("reader: exec #2")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"env::read",
  resource
) when {
  context.tool == slangGraph::Tool::"reader" &&
  resource.selector == "DEBUG"
};
@unfurl("answer")
@session("s-0001")
@where("reader: read #7")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"reader" &&
  resource.selector == "/scratch/ljp5718/slanggraph/workspace/unfurl/experiments/loop_dryrun/out/bin/work/abc.txt"
};
