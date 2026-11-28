# Agent 编排图（LangGraph）

> 由 `modules/graph/builder.py` 的 `mermaid_diagram()` 自动生成，与代码里的节点/边一一对应；改动图结构后请重新生成。
>
> 实线 = `add_edge` 固定连线，虚线 = `add_conditional_edges` 条件分支（标签是路由键）。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	classify(classify)
	contextualize(contextualize)
	retrieve(retrieve)
	generate(generate)
	self_check(self_check)
	broaden(broaden)
	escalate(escalate)
	prepare_ticket(prepare_ticket)
	approval_gate(approval_gate)
	create_ticket(create_ticket)
	order_query(order_query)
	finish(finish)
	__end__([<p>__end__</p>]):::last
	__start__ --> classify;
	approval_gate --> create_ticket;
	broaden --> retrieve;
	classify -. &nbsp;to_retrieve&nbsp; .-> contextualize;
	classify -. &nbsp;to_escalate&nbsp; .-> escalate;
	classify -. &nbsp;to_generate&nbsp; .-> generate;
	classify -. &nbsp;to_order&nbsp; .-> order_query;
	contextualize --> retrieve;
	create_ticket --> finish;
	escalate -.-> finish;
	escalate -. &nbsp;to_ticket&nbsp; .-> prepare_ticket;
	generate --> self_check;
	order_query --> finish;
	prepare_ticket --> approval_gate;
	retrieve -. &nbsp;to_broaden&nbsp; .-> broaden;
	retrieve -. &nbsp;to_escalate&nbsp; .-> escalate;
	retrieve -. &nbsp;to_generate&nbsp; .-> generate;
	self_check -. &nbsp;to_escalate&nbsp; .-> escalate;
	self_check -.-> finish;
	finish --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
