"""SEO landing content for the free tool previews. FAQ text is rendered visibly and as FAQPage JSON-LD."""

ORDER = ["domain-generator", "ai-text-editor", "prompt-optimizer", "image-captioning-ai"]

LANDINGS = {
    "domain-generator": {
        "path": "/tools/domain-generator",
        "name": "AI Domain Name Generator",
        "short": "Domain name ideas with live availability checks",
        "icon": "travel_explore",
        "title": "Free AI Domain Name Generator with Availability Check",
        "description": "Describe your business and get brandable domain name ideas, each checked against the domain registry. Free to try, no signup needed.",
        "h1": "AI domain name generator",
        "lead": "Describe what you are building. The generator suggests short, brandable domain names and checks each one against the public domain registry so you can see which look available.",
        "try": "domain",
        "premium": True,
        "steps": [
            "Describe the product, audience and tone in a sentence or two.",
            "The AI proposes names across strategies such as compound words, invented words and descriptive names.",
            "Each domain is looked up in the registry and marked available, taken or unknown.",
        ],
        "sections": [
            ["What makes a good domain name", "Short names that are easy to say and spell travel further by word of mouth. Avoid hyphens and numbers, prefer a name that hints at what you do, and check that the matching social handles are free before you commit."],
            ["How the availability check works", "Each suggestion is looked up in the public registration data service that replaced WHOIS. No record usually means the name is unregistered; a record means it is taken. Some registries rate-limit lookups, so a name can show as unknown. Always confirm at your registrar before buying, because a check is a snapshot, not a reservation."],
        ],
        "paid": [
            "Waves of up to 24 ideas per search, refined from the ones you like",
            "Exclude names you have already seen and steer with inspiration words",
            "Save favourites while you keep exploring",
        ],
        "faq": [
            ["Is the domain name generator free?", "Yes. You can run a few previews a day without an account; each preview suggests up to 8 names with availability checks. The full domain search with refinement and saved favourites is part of a Text Generator subscription."],
            ["Does it register domains for me?", "No. It suggests names and checks the registry. When you find one you like, register it with any domain registrar."],
            ["How accurate is the availability check?", "It reads live registry data, so 'taken' is reliable. 'Available' means no registry record was found at the time of the check; premium or reserved names can still be unavailable at a registrar."],
            ["Which extensions are checked?", "The generator mostly suggests .com names, plus other common extensions when they fit the brief. Every suggestion shown is checked individually."],
        ],
    },
    "ai-text-editor": {
        "path": "/ai-text-editor",
        "name": "AI Text Editor",
        "short": "Rewrite, shorten, fix grammar or continue your text",
        "icon": "edit_note",
        "title": "Free AI Text Editor: Rewrite, Shorten and Fix Grammar",
        "description": "Paste a paragraph and let AI rewrite it, shorten it, fix grammar or continue it. Free preview without signup, plus a full AI document editor.",
        "h1": "AI text editor",
        "lead": "Paste a paragraph and pick what you want: clearer wording, a shorter version, grammar fixes, a more formal tone, or a few more sentences in the same voice.",
        "try": "edit",
        "steps": [
            "Paste up to 1,500 characters of your own text.",
            "Choose an action: improve, shorten, fix grammar, make formal or continue.",
            "Copy the result, or compare it with your original and keep what you like.",
        ],
        "sections": [
            ["When an AI editor helps", "Use it to tighten a rough draft, make an email sound professional, cut a description to fit a character limit, or get unstuck by continuing a paragraph. It works best on text you already understand, so you can judge every change."],
            ["The full editor", "With a free account you get the full AI Text Editor: write from your cursor with Ctrl+Space, rewrite a selected passage with Ctrl+G, and keep your drafts saved in your account. A subscription adds the Text Generator API and the paid tools."],
        ],
        "paid": [
            "Write from cursor (Ctrl+Space) and rewrite a selection (Ctrl+G)",
            "Saved documents you can come back to",
            "API access to the same text models",
        ],
        "faq": [
            ["Is the AI text editor free?", "Yes. You can run a few previews a day here without signing up. Creating a free account opens the full document editor."],
            ["Do you keep the text I paste?", "The preview sends your text to the model to produce a result and does not save it to an account or document."],
            ["Will it change the meaning of my text?", "The improve, shorten and formal actions are instructed to keep your meaning and facts, and fix grammar only corrects errors. Always read the result before using it."],
            ["What languages does it support?", "The model handles most major languages and is asked to keep the language of your text."],
        ],
    },
    "prompt-optimizer": {
        "path": "/tools/prompt-optimizer",
        "name": "AI Prompt Optimizer",
        "short": "Turn a rough prompt into a clear, specific one",
        "icon": "auto_fix_high",
        "title": "Free AI Prompt Optimizer: Write Better Prompts Fast",
        "description": "Paste a rough prompt and get a clearer version with audience, format and success criteria added, plus a list of what changed. Free to try, no signup.",
        "h1": "AI prompt optimizer",
        "lead": "Paste the prompt you would give any AI chat or image model. The optimizer keeps your intent and adds the missing pieces: audience, output format, constraints and what a good answer looks like.",
        "try": "prompt",
        "premium": True,
        "steps": [
            "Paste a rough prompt, even a single line.",
            "The AI rewrites it with clearer instructions and lists what it changed.",
            "Copy the improved prompt into the model you use.",
        ],
        "sections": [
            ["What a strong prompt contains", "Good prompts name the task, the audience, the format of the answer, the constraints (length, tone, things to avoid) and how to judge success. Most weak prompts are missing two or three of these, which is why answers come back generic."],
            ["Preview versus the full optimizer", "The preview does one rewrite. The full Prompt Optimizer lets you say what should improve and what good looks like, then runs several rounds, scores each candidate against your goal and keeps the best one, with the feedback for every round."],
        ],
        "paid": [
            "Several improve-and-judge rounds with a score for each candidate",
            "Your own goals for the rewrite and your own success criteria",
            "The full history of changes and feedback",
        ],
        "faq": [
            ["Is the prompt optimizer free?", "Yes, you can run a few one-pass rewrites a day without an account. The multi-round optimizer with scoring is part of a subscription."],
            ["Which AI models are the prompts for?", "Any chat model. The improved prompt is plain text you can paste into any chat assistant, open model or the Text Generator API."],
            ["Will it change what I am asking for?", "It is instructed to keep your intent and not invent facts about you. Read the list of changes and remove anything you do not want."],
            ["Can I use it for image prompts?", "Yes, it works on image prompts too, though our Prompt Database has ready-made image prompts by model and style."],
        ],
    },
    "image-captioning-ai": {
        "path": "/tools/image-captioning-ai",
        "name": "Image Captioning AI",
        "short": "Describe any photo in a sentence, plus an API",
        "icon": "image_search",
        "title": "Free Image Caption Generator: AI Describes Your Photo",
        "description": "Upload a photo and get an AI caption describing it, useful for alt text and cataloguing. Free to try without signup; API available for bulk captioning.",
        "h1": "Image captioning AI",
        "lead": "Upload a photo and get a one-sentence description of what is in it. Captions are produced by Microsoft's GIT-base vision model, the same model behind our image caption API.",
        "try": "caption",
        "steps": [
            "Choose a JPEG, PNG, WebP or GIF up to 4 MB.",
            "The image is sent to the captioning model, which describes the main subject and scene.",
            "Edit the caption into alt text, a product description or a search tag.",
        ],
        "sections": [
            ["Using captions as alt text", "A generated caption is a good first draft of alt text, but alt text should describe what matters in context. Add names, text visible in the image and why the image is on the page; drop details that do not help someone who cannot see it."],
            ["Captioning at scale", "The image caption API accepts a file or an image URL and returns JSON, so you can caption product catalogues, photo libraries or user uploads in bulk. Subscribers get an API secret and code samples in JavaScript, Python and curl on this page."],
        ],
        "paid": [
            "REST API at api.text-generator.io/api/v1/image-caption",
            "Caption by file upload or image URL, in fast or quality mode",
            "API secret shared with the rest of the Text Generator API",
        ],
        "faq": [
            ["Is the image caption generator free?", "Yes, you can caption a few images a day without signing up. Captioning through the API needs a subscription."],
            ["Which model writes the captions?", "Microsoft's GIT-base image-to-text model. It writes short, literal descriptions; it does not read long text in images or identify people."],
            ["Do you store uploaded images?", "The preview sends your image to the captioning service to produce a caption and does not add it to an account or gallery."],
            ["Can it write captions for social media?", "It describes the image literally. For a social post, paste the caption into the AI text editor and ask it to rewrite it in your tone."],
        ],
    },
}

for _ft in LANDINGS.values():
    _ft["faq_ld"] = [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in _ft["faq"]
    ]
