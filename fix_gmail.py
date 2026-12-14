with open('src/gpu_ia/collectors/gmail_collector.py', 'r') as f:
    content = f.read()

# Find the script section
idx = content.find('script = """(row, folderPrefix)')
if idx >= 0:
    # Find the end of the broken section - look for the closing """, row, folder_prefix)
    end_idx = content.find('}""", row, folder_prefix)', idx)
    if end_idx >= 0:
        end_idx += len('}""", row, folder_prefix)')
        print(f"Found broken section from {idx} to {end_idx}")

        # Replace with fixed version
        fixed = '''                            script = """(row, folderPrefix) => {
                                // Try to find the thread URL from onclick or data attributes
                                const onclick = row.getAttribute('onclick') || '';
                                const jslog = row.getAttribute('jslog') || '';
                                const dataThreadId = row.getAttribute('data-thread-id') || '';
                                const rowId = row.getAttribute('id') || '';

                                // Debug: return all attributes for inspection
                                const attrs = {onclick, jslog, dataThreadId, rowId};

                                // Look for thread URL pattern in onclick
                                const urlMatch = onclick.match(/#(?:inbox|sent|starred|imp|all|snoozed|drafts|spam|trash|search)\\/([^'"\\s&]+)/);
                                if (urlMatch) return {thread_url: urlMatch[0], attrs};

                                // Look in jslog for thread-f pattern (direct)
                                let threadMatch = jslog.match(/thread-f:([\\w-]+)/);

                                // If not found directly, try to decode base64 parts of jslog
                                // jslog format: "number; something; 1:base64data; 4:W10."
                                if (!threadMatch) {
                                    const parts = jslog.split(';');
                                    for (const part of parts) {
                                        const trimmed = part.trim();
                                        if (trimmed.startsWith('1:')) {
                                            let b64 = trimmed.substring(2);
                                            // Handle truncated base64 (ends with ..)
                                            b64 = b64.replace(/\\.+$/, '');
                                            // Add padding if needed
                                            while (b64.length % 4 !== 0) {
                                                b64 += '=';
                                            }
                                            try {
                                                const decoded = atob(b64);
                                                const decodedMatch = decoded.match(/thread-f:([\\w-]+)/);
                                                if (decodedMatch) {
                                                    threadMatch = decodedMatch;
                                                    break;
                                                }
                                            } catch (e) {
                                                // Ignore decode errors
                                            }
                                        }
                                    }
                                }

                                if (threadMatch) {
                                    // Use the provided folder prefix
                                    return {thread_url: folderPrefix + '/' + threadMatch[1], attrs};
                                }

                                // Try data-thread-id
                                if (dataThreadId) {
                                    return {thread_url: folderPrefix + '/' + dataThreadId, attrs};
                                }

                                return {thread_url: null, attrs};
                            }"""
                            result = await self._page.evaluate(script, row, folder_prefix)'''

        new_content = content[:idx] + fixed + content[end_idx:]

        with open('src/gpu_ia/collectors/gmail_collector.py', 'w') as f:
            f.write(new_content)
        print("Fixed!")
    else:
        print("Could not find end of broken section")
else:
    print("Could not find start of script section")
