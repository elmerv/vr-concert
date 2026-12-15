# Letting Cursor drive Unreal with MCP

This guide connects Cursor to the Unreal Editor so you can type "add a point light" in Cursor chat and see it appear in your level. It also explains how MCP works, so you can talk about it in an interview.

**Your setup**

| What | Value |
| --- | --- |
| Engine | Unreal Engine 5.8.4 (`Z:\Apps\Epic Games\UE_5.8`) |
| Project | `Z:\VirtualConcert\VirtualConcert.uproject` |
| MCP server | Epic's built-in **Unreal MCP** plugin (`ModelContextProtocol`, experimental) plus the **EditorToolset** plugin |
| Address | `http://localhost:8000/mcp` |
| Cursor config | `C:\Users\vasqu\.cursor\mcp.json` |

## 1. What MCP is

**MCP (Model Context Protocol)** is an open standard that lets an AI app use outside tools in one shared way. Before MCP, every AI app needed custom glue for every tool. With MCP, a tool is written once as an "MCP server", and any MCP-aware app can use it. People call it "USB-C for AI tools".

### The three roles

- **Host**: the app you talk to. Here, that is **Cursor**.
- **Client**: the piece inside the host that holds one connection to one server. Cursor starts one client per entry in `mcp.json`.
- **Server**: the program that offers the abilities. Here, that is the **Unreal Editor** with the MCP plugin turned on.

The AI model never touches Unreal directly. It asks Cursor to call a tool. Cursor's client sends the request to the server. Unreal does the work and sends back the result.

### What a server can offer

- **Tools**: actions the model can call, like "spawn actor" or "create material". Each tool has a name, a description, and a JSON schema for its inputs. Tools are the main thing you will use.
- **Resources**: read-only data the model can look at, like a file or a list of assets. Each resource has a URI.
- **Prompts**: saved prompt templates the server offers, which the user picks, like "set up outdoor lighting".

### How messages travel (transport)

Every message is **JSON-RPC 2.0**: a small JSON object with a `method` (like `tools/list` or `tools/call`), `params`, and an `id`. A session starts with `initialize`, where both sides agree on a protocol version and what each one supports.

The JSON can travel two ways:

- **stdio**: the host starts the server as a child program and talks over its standard input and output. This is simple and local only. Most community servers that run with `npx` or `uvx` work this way.
- **Streamable HTTP**: the server is already running and listens on a URL. The host sends HTTP `POST` requests, and the server can stream replies back as Server-Sent Events. **Unreal's plugin uses this one**, because the editor is already running and can't be started by Cursor.

## 2. How the Unreal server works

1. When the editor opens `VirtualConcert`, the **Unreal MCP** plugin starts a small web server inside the editor on `localhost:8000/mcp`. Auto-start is turned on in `Config\DefaultEditorPerProjectUserSettings.ini`.
2. The **EditorToolset** plugin registers groups of tools ("toolsets") for actors, assets, Blueprints, materials, curve tables, static meshes, the scene, and more. They are written in Python on top of Unreal's editor scripting.
3. To keep the tool list short, the server uses **tool search**. Cursor first sees only three tools:
   - `list_toolsets`: lists what is available.
   - `describe_toolset`: shows the tools in one toolset and their inputs.
   - `call_tool`: runs a tool from a toolset.

   The model looks up what it needs and then calls it. This saves context. You can turn tool search off under **Project Settings > Plugins > Model Context Protocol > Enable Tool Search** to see every tool listed directly.
4. Every tool runs on the editor's main thread, the same as clicking a button yourself. That means **Undo (Ctrl+Z) works** for most edits.

The server only listens on `localhost` and rejects browser requests from other websites, so other computers and web pages can't reach it.

**Why this server?** Community servers exist, like `chongdashu/unreal-mcp` and `flopperam/unreal-engine-mcp` (both MIT licensed). They need a Python bridge plus a C++ plugin compiled for your engine version. UE 5.8 already ships Epic's own server, so there is nothing extra to download, build, or trust, and it can handle actors, materials, and Blueprints.

## 3. Turning it on and checking it

The setup is done. You only need to restart the editor and Cursor.

1. In Unreal, **File > Save All**, then close the editor.
2. Double-click `Z:\VirtualConcert\VirtualConcert.uproject`. If it asks to enable or rebuild plugins, click **Yes**. The first open from this folder rebuilds shaders and caches, so it can take a few minutes.
3. Check that the server started. Open **Window > Output Log** and type `MCP` in its search box. You should see:
   `Starting MCP server on port 8000`
   - If it did not start, type this in the editor's console (the `Cmd` box at the bottom) and press Enter: `ModelContextProtocol.StartServer`
4. Optional test from **cmd** (proves the server answers without Cursor):

   ```
   curl -s -X POST http://localhost:8000/mcp -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"2025-06-18\",\"capabilities\":{},\"clientInfo\":{\"name\":\"curl\",\"version\":\"1\"}}}"
   ```

   A reply with `"serverInfo"` in it means the server works. That reply is the `initialize` handshake from section 1.
5. Fully quit Cursor (close every window) and open it again.
6. In Cursor, open **Settings > Tools & MCP** (on older versions: **Settings > MCP**). You should see **unreal** with a green dot and its tools. If the dot is red, Unreal is not open or the server is not running. Fix that, then click the refresh or toggle button next to it.
7. In a Cursor chat, ask: `Use the unreal MCP server to list the available toolsets.` Cursor will ask before it runs a tool. Click **Run** (or **Allow**).

The Cursor side is this entry in `C:\Users\vasqu\.cursor\mcp.json`:

```json
{
  "mcpServers": {
    "unreal": {
      "url": "http://localhost:8000/mcp"
    }
  }
}
```

A `url` means HTTP transport. A stdio server would have `command` and `args` instead. If you add more servers later, add them inside `mcpServers` next to `unreal`; don't replace the file.

## 4. Exercises

Do these in order, with the `VirtualConcert` level open. After each one, look at the editor to see what changed, and look at the tool calls Cursor shows in chat. Those tool calls are MCP messages.

### Exercise 1: spawn a light and a sphere

Ask Cursor:

> Using the unreal MCP tools, spawn a Point Light at (0, 0, 300) with intensity 5000, and a Sphere static mesh actor at (0, 0, 100). Label them "MCP_Light" and "MCP_Sphere".

Check that both actors appear in the **Outliner**. Then press **Ctrl+Z** in the editor and watch them disappear. That proves the edits go through the normal editor undo.

**What to notice:** the model first calls `list_toolsets` and `describe_toolset`, and then `call_tool`. That is MCP tool discovery happening in front of you.

### Exercise 2: create the M_Glow material

Ask Cursor:

> Using the unreal MCP tools, create a material at /Game/Concert/M_Glow. Add a Scalar Parameter named Bass (default 1), multiply it by a Constant3Vector color (0.2, 0.6, 1.0) and by 20, and connect the result to Emissive Color. Save it. Then apply it to MCP_Sphere.

Check it by opening `M_Glow` in the Content Browser. The graph should match step 3 in `docs\unreal.md`.

### Exercise 3: build BP_SongVisuals

First import the Sound Wave and the curve CSV by hand, following `docs\unreal.md` section 2. Then ask:

> Read Z:\analysis\docs\unreal.md section 3. Using the unreal MCP tools, build BP_SongVisuals at /Game/Concert/BP_SongVisuals exactly as described: Audio, Point Light and Sphere Static Mesh (M_Glow) components, a Song Curves Curve Table variable, the BeginPlay dynamic material + Play logic, and the On Audio Playback Percent graph that drives light intensity from "energy" and the Bass parameter from "bass". Compile it and report any errors. Do one step at a time and tell me what you did.

Open the Blueprint and compare it to the guide. Set the Sound and the Song Curves default yourself if the model could not find your assets. Drag it into the level and press **Play**.

**What to notice:** this is a long, multi-step job. Asking for "one step at a time" makes failures easy to spot. Blueprint graphs are the hardest thing for an AI to get right, so check the wiring.

## 5. Safety tips

- **Commit before you experiment.** The project now uses git, with Git LFS for `.uasset` and `.umap` files. Before a session, run this in cmd:

  ```
  cd /d Z:\VirtualConcert
  git add -A
  git commit -m "before MCP session"
  ```

  To throw away everything since the last commit, close the editor first, then run `git restore .` and `git clean -fd Content`.
- **Read the tool call before clicking Run.** Leave Cursor's auto-run off for this server. The tools can delete assets and rewrite Blueprints.
- **Ctrl+Z** in the editor undoes most single edits.
- **Only localhost.** Don't change the HTTP bind address or forward port 8000. The server has no password.
- **Experimental plugin.** Epic says not to ship games with it. It is a development tool. It is editor-only, so it won't end up in a packaged VR build.
- **Only install MCP servers you trust.** A server runs with your permissions. Its tool descriptions go straight into the AI's context, so a bad server can try to steer the model ("prompt injection").
- **Close the editor before pulling or restoring with git**, so Unreal doesn't keep stale copies of assets in memory.

## 6. Interview talking points

1. **"What problem does MCP solve?"** It turns an M×N integration problem into M+N. Each AI host implements the client once, each tool implements the server once, and they all work together. I used Epic's Unreal MCP server with Cursor without writing any glue code.
2. **"Explain host, client, and server."** Cursor is the host and owns the model and the user's permission. It runs one client per server connection. Unreal is the server and exposes tools. The model only proposes tool calls, and the host decides whether to run them. That is the trust boundary.
3. **"stdio or HTTP: when do you pick which?"** stdio fits a local helper the host can start and stop. Streamable HTTP fits a process that is already running, or a remote service. Unreal uses HTTP because the editor has its own lifetime. HTTP also brings duties: sessions (`Mcp-Session-Id`), checking the `Origin` header against DNS-rebinding attacks, and binding to localhost or adding auth.
4. **"How do you handle a server with hundreds of tools?"** Tool definitions use up the model's context. Epic's server uses tool search, with three meta-tools (`list_toolsets`, `describe_toolset`, `call_tool`) so the model loads tool details only when needed. It's a real trade-off: fewer tokens and better tool choice, at the cost of an extra round-trip.
5. **"What are the security risks?"** Prompt injection through tool descriptions or tool results, servers with too much power (they can delete project files), and exposed network ports. My answers: keep the human approving each call, use version control so changes can be undone, bind to localhost only, and install servers from official sources only.

**Questions you could ask them:** Do your teams build internal MCP servers or use off-the-shelf ones? How do you decide which tools an agent may run without approval? Do you use stdio or remote HTTP servers, and how do you handle auth for remote ones?
