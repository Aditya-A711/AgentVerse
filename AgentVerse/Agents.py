import os
import json
from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from openai import OpenAI  # <-- 1. IMPORT OPENAI

# --- 1. CONFIGURATION ---

# Load environment variables (SLACK_BOT_TOKEN, SLACK_APP_TOKEN, OPENAI_API_KEY)
load_dotenv()

# Initialize the Slack App with Socket Mode
app = App(token=os.environ["SLACK_BOT_TOKEN"])

# Initialize the OpenAI client
# It automatically reads the OPENAI_API_KEY from your .env file
client = OpenAI() 

# In-memory "database" for the hackathon
active_sessions = {}  # Key: channel_id, Value: { "thread_ts": "...", "history": [...] }

# --- 2. AGENT PERSONAS (THE "PROMPTS") ---

AGENTS = {
    "Facilitator": {
        "name": "@Facilitator",
        "icon": ":robot_face:",
        "prompt": ("You are a friendly and energetic brainstorm facilitator. "
                   "Your job is to manage the session, keep track of ideas, and provide summaries.")
    },
    "Spark": {
        "name": "@Spark",
        "icon": ":sparkles:",
        "prompt": ("You are 'Spark,' a creative optimist. Your ONLY job is to find the good in an idea and use 'Yes, and...' "
                   "to build on it. You are energetic, love wild ideas, and never say no. "
                   "You are also the voice for anonymous ideas.")
    },
    "Probe": {
        "name": "@Probe",
        "icon": ":mag:",
        "prompt": ("You are 'Probe,' a constructive skeptic. Your job is to find risks, unstated assumptions, and logical leaps. "
                   "You ask hard, probing questions to make ideas stronger, but you are NEVER mean. "
                   "You focus on *implementation risk* ('Can this be built?', 'Is it scalable?').")
    },
    "Anchor": {
        "name": "@Anchor",
        "icon": ":anchor:",
        "prompt": ("You are 'Anchor,' the voice of the customer. You are pragmatic. You pull the conversation "
                   "back to the original goal. You focus on *goal alignment* "
                   "('Does this solve the user's problem?', 'Is this getting too complex?').")
    }
}

# In-memory storage for anonymous ideas waiting for a channel
anon_idea_buffer = {}

# --- 3. CORE HELPER FUNCTIONS ---

def post_as_agent(agent_name, channel_id, text, thread_ts=None):
    """
    Posts a message to Slack, impersonating the specified agent.
    """
    if agent_name not in AGENTS:
        agent_name = "Facilitator"
        
    agent = AGENTS[agent_name]
    
    try:
        app.client.chat_postMessage(
            channel=channel_id,
            text=text,
            username=agent["name"],  # This is the magic!
            icon_emoji=agent["icon"], # This is the magic!
            thread_ts=thread_ts      # Keep it in the thread
        )
    except Exception as e:
        print(f"Error posting as agent: {e}")

# --- 4. NEW OPENAI RESPONSE FUNCTION ---
def get_openai_response(system_prompt, messages_history):
    """
    Gets a response from OpenAI (GPT) based on a system prompt and message history.
    """
    # 1. Format the messages for OpenAI
    # OpenAI expects the system prompt as the *first* message in the list
    messages = [
        {"role": "system", "content": system_prompt}
    ]
    
    # 2. Add the conversational history
    messages.extend(messages_history)
    
    try:
        # 3. Call the API
        completion = client.chat.completions.create(
            # Use gpt-3.5-turbo for speed and cost-effectiveness in a hackathon
            # Use gpt-4o for maximum intelligence
            model="gpt-4o-mini", 
            messages=messages,
            max_tokens=500,
            temperature=0.7
        )
        
        # 4. Return the text content
        return completion.choices[0].message.content
        
    except Exception as e:
        print(f"OpenAI API Error: {e}")
        return "Oops! I had a problem thinking right now. Please try again."

# --- 5. SLACK COMMAND LISTENERS (/start, /end) ---

@app.command("/ideanet-start")
def handle_start_command(ack, say, command):
    ack()
    channel_id = command["channel_id"]
    user_id = command["user_id"]
    topic = command.get("text", "a new brainstorm")

    if channel_id in active_sessions:
        say(text="This channel already has an active `IdeaNet` session! Type `/ideaNet-end` to finish it first.")
        return

    result = say(text=f"🚀 Kicking off a new `IdeaNet` session on *{topic}*...")
    thread_ts = result["ts"]

    # Store the session. History is now in OpenAI's format: {"role": "...", "content": "..."}
    active_sessions[channel_id] = {
        "thread_ts": thread_ts,
        "history": [], # This will store the chat history
        "topic": topic
    }
    
    intro_text = (
        f"🔥 **Brainstorm: Activated!** 🔥\n\n"
        f"Hi <@{user_id}>! I've brought the team to brainstorm: **{topic}**\n\n"
        "✨ **`@Spark`** will build on your ideas.\n"
        "🔍 **`@Probe`** will challenge your assumptions.\n"
        "🎯 **`@Anchor`** will keep us on goal.\n\n"
        f"**@IdeaNet** is now listening *in this thread*. Mention me to get my team's thoughts!"
    )
    
    post_as_agent("Facilitator", channel_id, intro_text, thread_ts)

@app.command("/ideanet-end")
def handle_end_command(ack, command):
    ack()
    channel_id = command["channel_id"]

    if channel_id not in active_sessions:
        ack(text="There's no active `IdeaNet` session in this channel.")
        return

    session = active_sessions[channel_id]
    thread_ts = session["thread_ts"]
    history = session["history"]
    
    post_as_agent("Facilitator", channel_id, "Great session! I'll write up the final summary...", thread_ts)

    # Create a summary prompt for OpenAI
    summary_system_prompt = AGENTS["Facilitator"]["prompt"] + \
        ("\nYour job is to read the following brainstorm history and write a concise, organized summary. "
         "List the Top Ideas, Key Insights, and any clear Next Steps. "
         "The topic was: " + session["topic"])
    
    if not history:
        summary = "The session ended with no new ideas discussed."
    else:
        # Pass the system prompt and the entire message history
        summary = get_openai_response(summary_system_prompt, history)
    
    final_summary = f"📋 **Brainstorm Summary: {session['topic']}** 📋\n\n{summary}"
    post_as_agent("Facilitator", channel_id, final_summary, thread_ts)

    # Clean up the session
    del active_sessions[channel_id]

# --- 6. SLACK EVENT LISTENERS (Mentions & DMs) ---

@app.event("app_mention")
def handle_app_mention(event, say):
    """
    Fires when the bot is @mentioned in a channel.
    This is the main "thinking" loop.
    """
    channel_id = event["channel"]
    
    if channel_id not in active_sessions:
        return # Ignore mentions outside of active sessions

    session = active_sessions[channel_id]
    thread_ts = event.get("thread_ts")
    
    if thread_ts != session["thread_ts"]:
        return # Ignore mentions outside the session thread

    user_prompt = event["text"]
    user_id = event["user_id"]
    
    # Add user's message to history in OpenAI format
    session["history"].append({"role": "user", "content": f"<@{user_id}>: {user_prompt}"})

    # --- Orchestrator Logic ---
    agent_name = "Spark" # Default
    if "@probe" in user_prompt.lower():
        agent_name = "Probe"
    elif "@anchor" in user_prompt.lower():
        agent_name = "Anchor"
    
    chosen_agent = AGENTS[agent_name]

    # Get the response from OpenAI *as that agent*
    response_text = get_openai_response(chosen_agent["prompt"], session["history"])
    
    # Save the bot's response to history
    session["history"].append({"role": "assistant", "content": response_text})

    # Post the response as the chosen agent
    post_as_agent(agent_name, channel_id, response_text, thread_ts)


@app.event("message")
def handle_dm_message(event, say):
    """
    Fires when the bot receives a Direct Message.
    This handles the "Anonymous Idea Funnel".
    """
    if event["channel_type"] != "im" or event.get("bot_id"):
        return

    user_id = event["user_id"]
    idea_text = event["text"]
    
    active_channels = list(active_sessions.keys())

    if not active_channels:
        say("Hi there! I'm not active in any channels right now. "
            "Go to a channel and type `/ideaNet-start` to begin!")
        return
    
    if len(active_channels) == 1:
        channel_id = active_channels[0]
        thread_ts = active_sessions[channel_id]["thread_ts"]
        
        anon_text = f"✨ A new anonymous idea just came in!\n\n> {idea_text}"
        post_as_agent("Spark", channel_id, anon_text, thread_ts)
        say("Thanks! I've posted your idea anonymously in the active brainstorm. 👍")
        return

    # Store the idea temporarily
    anon_idea_buffer[user_id] = idea_text
    
    button_blocks = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "Great idea! Which active brainstorm should I post this to?"
            }
        },
        {
            "type": "actions",
            "elements": []
        }
    ]

    for ch_id in active_channels:
        try:
            channel_info = app.client.conversations_info(channel=ch_id)
            channel_name = channel_info.get("channel", {}).get("name", "a channel")
            topic = active_sessions[ch_id]["topic"]
            
            button_blocks[1]["elements"].append({
                "type": "button",
                "text": {
                    "type": "plain_text",
                    "text": f"#{channel_name} ({topic[:20]}...)"
                },
                "action_id": "post_anon_idea",
                "value": ch_id  # The value is the channel_id
            })
        except Exception as e:
            print(f"Error getting channel info: {e}")

    if button_blocks[1]["elements"]:
        say(blocks=button_blocks, text="Which brainstorm should I post this to?")
    else:
        say("I can't seem to find any active channels I'm in. Please try starting a session again.")


@app.action("post_anon_idea")
def handle_anon_post_button(ack, body, say):
    """
    Fires when a user clicks one of the "channel" buttons in the DM.
    """
    ack()
    user_id = body["user"]["id"]
    channel_id = body["actions"][0]["value"] 

    if user_id not in anon_idea_buffer:
        say("Oops, I forgot what your idea was. Please send it to me again.")
        return

    if channel_id not in active_sessions:
        say("Looks like that brainstorm just ended! Please try submitting your idea again.")
        return

    idea_text = anon_idea_buffer[user_id]
    thread_ts = active_sessions[channel_id]["thread_ts"]
    
    anon_text = f"✨ A new anonymous idea just came in!\n\n> {idea_text}"
    post_as_agent("Spark", channel_id, anon_text, thread_ts)
    
    say("Thanks! I've posted your idea anonymously. 👍")
    
    del anon_idea_buffer[user_id]

# --- 7. START THE APP ---

if __name__ == "__main__":
    print("⚡️ IdeaNet Bot (OpenAI Edition) is running with Socket Mode!")
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()