import os

path = 'qa_agent/reporting.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

content = content.replace('ln=True', 'new_x="LMARGIN", new_y="NEXT"')

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Replaced ln=True successfully.")
