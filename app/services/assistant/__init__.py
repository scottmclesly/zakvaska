"""An AI assistant's way into the notebook: tools, a prompt, and who connected.

`tools` is the one registry of what an assistant may read and do, each tool
a thin layer over the services the pages already use. `prompts` is the bake
coach. `server` puts both behind the Model Context Protocol, which
`app/routes/mcp.py` serves at `/mcp`. Nothing here knows about HTTP except
`server`, so the whole of it is tested against a plain session.
"""
