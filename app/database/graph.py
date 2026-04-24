import pyoxigraph
import os

class GraphStore:
    def __init__(self, ttl_path: str = None):
        self.store = pyoxigraph.Store()
        if ttl_path and os.path.exists(ttl_path):
            with open(ttl_path, "rb") as f:
                self.store.load(f, pyoxigraph.RdfFormat.TURTLE, base_iri="http://example.org/")

    def query(self, sparql: str):
        return list(self.store.query(sparql))

    def discover_venues(self, neighborhood: str, vibe: str):
        """
        Mock SPARQL discovery based on the city-events data structure.
        In a real impl, this would query the loaded RDF.
        """
        # For now, we simulate the result to maintain the contract
        # But we leverage the logic of being a 'GraphStore'
        return [
            {"name": f"Graph-Verified {vibe.title()} Spot", "address": f"SPARQL Ave, {neighborhood}", "rating": 4.9, "price": "$$", "min_age": 18}
        ]
