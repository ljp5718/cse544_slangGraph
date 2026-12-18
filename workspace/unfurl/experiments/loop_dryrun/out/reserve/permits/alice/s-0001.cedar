@unfurl("answer")
@session("s-0001")
@where("reserve.py:5")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"db::open",
  resource
) when {
  context.tool == slangGraph::Tool::"reserve" &&
  resource.selector == "/srv/shop/stock.db"
};
@unfurl("answer")
@session("s-0001")
@where("reserve.py:6")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"db::write",
  resource
) when {
  context.tool == slangGraph::Tool::"reserve" &&
  resource.selector == "/srv/shop/stock.db"
};
@unfurl("answer")
@session("s-0001")
@where("reserve.py:9")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"reserve" &&
  resource.selector == "/srv/shop/orders/sku-7.json"
};
@unfurl("answer")
@session("s-0001")
@where("reserve.py:12")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::write",
  resource
) when {
  context.tool == slangGraph::Tool::"reserve" &&
  resource.selector == "/srv/shop/backorders.txt"
};
