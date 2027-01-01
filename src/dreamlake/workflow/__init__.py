"""Stream a graph of working agents to a live DreamLake canvas.

    import dreamlake.workflow as wf

    with wf.session("desk", namespace="acme") as s:
        photo = s.input("Photo", images=["desk.jpg"])
        planner = s.agent("Planner", intent="Split the photo into objects", input=photo)
        with planner.doing("Outline the objects", skill="segment", focus=photo):
            objects = planner.segments("desk.jpg", [wf.polygon(points, "mug")])
        mug = planner.spawn("Mug", intent="Rebuild the mug", input=objects)
        mug.residual(0.8, target=0.01)
"""

from .graph import Agent, Node, Review, Session, box, line, point, polygon, session
from .people import Act, Stopped
from .serve import Request, serve
from .source import Source, SourceFile
from .space import camera, item, layer
from .transport import FileSink, HttpSink, MemorySink, WorkflowError, replay

__all__ = [
    "Act", "Agent", "FileSink", "HttpSink", "MemorySink", "Node", "Request", "Review", "Session", "Source", "SourceFile",
    "Stopped", "WorkflowError",
    "box", "camera", "item", "layer", "line", "point", "polygon", "replay", "serve", "session",
]
