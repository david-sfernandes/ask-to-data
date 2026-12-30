# Grafo

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
 __start__([<p>__start__</p>]):::first
 load_catalog(load_catalog)
 generate_query(generate_query)
 validate_query(validate_query)
 execute_query(execute_query)
 generate_response(generate_response)
 handle_fail(handle_fail)
 __end__([<p>__end__</p>]):::last
 __start__ --> load_catalog;
 execute_query -.-> generate_query;
 execute_query -.-> generate_response;
 execute_query -.-> handle_fail;
 generate_query --> validate_query;
 load_catalog -.-> generate_query;
 load_catalog -.-> handle_fail;
 validate_query -.-> execute_query;
 validate_query -.-> generate_query;
 validate_query -.-> handle_fail;
 generate_response --> __end__;
 handle_fail --> __end__;
 classDef default fill:#f2f0ff50,line-height:1.2
 classDef first fill-opacity:0
 classDef last fill:#bfb6fc60
```
