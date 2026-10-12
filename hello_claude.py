import os                           #let's python read environment variables
from dotenv import load_dotenv      # reads your .env file and loads the environment variables
from anthropic import Anthropic     #Anthropic's official python library

load_dotenv()  # Load Anthropic key from .env file

#create a client: the object that talks to the Claude API
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

# Send one message to Claude and wait for the reply
response = client.messages.create(
    model = "claude-sonnet-5-5",    #specify model choice
    max_tokens=300,                 #cap reply length to preserve tokens
    messages=[
        {"role": "user", "content": "In two sentences, what is RAG?"}
    ],
)

#reply comes back as list of context blocks; first being text
print(response.content[0].text)  #print the text of the reply

print("Input Tokens:", response.usage.input_tokens)  #print the number of input tokens used
print("Output Tokens:", response.usage.output_tokens)  #print the number of output tokens used