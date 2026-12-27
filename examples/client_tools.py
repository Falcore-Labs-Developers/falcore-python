"""Client tools: let the agent act inside your editor. Register tools for a session, list them, and let the runner answer the agent's calls.

    FALCORE_API_KEY=fal_test_... python client_tools.py
"""

from falcore import Catalyst, ClientToolRunner, Param, Tool

catalyst = Catalyst()  # reads FALCORE_API_KEY; creates a session for you
print("session:", catalyst.session_id)

place_clip = Tool(
    name="place_clip",
    description="Place an audio file on the timeline",
    params=[
        Param("file_id", "string", "The file to place", required=True),
        Param("start", "number", "Start time in seconds", required=True),
    ],
)
result = catalyst.tools.register([place_clip])
print("registered:", result.accepted, "as", result.client_id)

for tool in catalyst.tools.list():
    print("listed:", tool.name, "-", tool.description)

# Let the agent use the tools in a chat turn: the runner calls your function when the agent asks for the tool.
runner = ClientToolRunner(catalyst, "sdk")


@runner.tool(
    "place_clip",
    description="Place an audio file on the timeline",
    input_schema=place_clip.to_definition()["input_schema"],
)
def handle_place_clip(call):
    print("agent asked for:", call.tool_name, call.arguments)
    return {"track": 2, "offset": call.arguments["start"]}


answer = runner.run(message="Put a whoosh at 2.5 seconds")
print("agent says:", answer.reply)

catalyst.update_session_id("customer-42")  # a new session: its tools are separate
print("tools in customer-42:", len(catalyst.tools.list()))
