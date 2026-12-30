from ask_to_data.config import get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.graph.build import build_graph
from ask_to_data.graph.llm import create_llm
from ask_to_data.sources.service import SourceService

if __name__ == "__main__":
    settings = get_settings()
    engine = get_app_engine()
    service = SourceService(engine, settings)
    llm = create_llm(settings)
    graph = build_graph(service, llm, settings)
    diagram = graph.get_graph().draw_mermaid()
    with open("docs/graph.md", "w") as f:
        data = f""" # Grafo

        ```mermaid
        {diagram}
        ```
        """
        f.write(data)
        print("> docs/graph.md generated")
