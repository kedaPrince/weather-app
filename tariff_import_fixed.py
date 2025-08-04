import pdfplumber
import mysql.connector
import re
from datetime import datetime

# Debug log setup
debug_file = open('tariff_import_debug.log', 'w', encoding='utf-8')
debug_file.write(f"=== Tariff Import Debug Log - {datetime.now()} ===\n")

def log_debug(message):
    debug_file.write(message + "\n")
    debug_file.flush()
    print(message)

# Database connection
try:
    conn = mysql.connector.connect(
        host='localhost',
        user='root',
        password='',
        database='importtest'
    )
    cursor = conn.cursor(dictionary=True)
    log_debug("✅ Database connection established")
except Exception as e:
    log_debug(f"❌ Database connection failed: {str(e)}")
    raise

# Patterns based on PDF structure - made more flexible
main_heading_pattern = re.compile(r'(\d{4}\.\d{1,2})(?:\s|$)')  # Like 2403.91, 2404.1, 2404.11
subheading_pattern = re.compile(r'(\d{4}\.\d{2}\.\d{2,3})')   # Like 2403.91.20, 2404.11.1
table_row_pattern = re.compile(r'(\d{4}\.\d{2}\.\d{2,3})\s*(\d+)\s*(.+)')  # More flexible spacing
duty_columns = ['general', 'eu_uk', 'efta', 'sadc', 'mercosur', 'afcfta']

pdf_path = "tarrif.pdf"

def clean_duty(val):
    """Clean and format duty values according to specifications"""
    if not val or str(val).strip().lower() in ('free', '-', 'n/a', ''):
        return "0"
    
    val = str(val).lower().strip()
    
    # Handle percentage values
    if '%' in val:
        # Extract just the number from percentage
        percent_match = re.search(r'(\d+(?:\.\d+)?)', val)
        if percent_match:
            return percent_match.group(1)
    
    # Handle complex duty expressions like "860c/kg less 85% with a maximum of 44%"
    if 'c/kg' in val and ('less' in val or 'maximum' in val or 'minimum' in val):
        return "9999.9"
    
    # Handle simple c/kg values like "110c/kg"
    if 'c/kg' in val and not any(word in val for word in ['less', 'maximum', 'minimum']):
        ckg_match = re.search(r'(\d+(?:\.\d+)?)c/kg', val)
        if ckg_match:
            return "9999.9"  # As per your specification
    
    # Handle other numeric values
    numeric_match = re.search(r'(\d+(?:\.\d+)?)', val)
    if numeric_match:
        return numeric_match.group(1)
    
    return "0"

def clean_description(text):
    """Clean description text"""
    if not text:
        return ""
    
    # Remove leading codes and numbers
    text = re.sub(r'^[\d\.\s-]+', '', text)
    # Remove trailing units and duty info
    text = re.sub(r'[\s-]*(kg|u|t|%|free|c\/kg)[\s-]*$', '', text, flags=re.IGNORECASE)
    # Clean up extra spaces and dashes
    text = re.sub(r'[-\s]+', ' ', text).strip()
    return text

def is_bold_text(char_obj):
    """Check if text is bold based on font properties"""
    if hasattr(char_obj, 'fontname'):
        fontname = char_obj.get('fontname', '').lower()
        return 'bold' in fontname or 'black' in fontname
    return False

def extract_text_with_formatting(page):
    """Extract text while preserving bold formatting information"""
    formatted_lines = []
    
    try:
        # Method 1: Try table extraction first for structured data
        log_debug("🔍 Trying table extraction...")
        tables = page.extract_tables()
        
        for table in tables:
            for row in table:
                if row and any(cell for cell in row if cell and str(cell).strip()):
                    # Filter out None values and convert to strings
                    clean_row = [str(cell).strip() if cell else '' for cell in row]
                    # Join with single spaces, but preserve structure
                    line_text = ' '.join(clean_row).strip()
                    
                    if line_text and len(line_text) > 10:  # Skip very short lines
                        # Check if this looks like a code line
                        if re.match(r'^\d{4}\.\d', line_text):
                            formatted_lines.append({
                                'text': line_text,
                                'is_bold': False  # Will determine bold later
                            })
        
        # Method 2: If no good table data, try character extraction with better line detection
        if not formatted_lines:
            log_debug("🔍 No table data found, trying character extraction...")
            chars = page.chars
            
            if chars:
                # Group characters by y-coordinate to form lines
                lines_dict = {}
                
                for char in chars:
                    y = round(char.get('top', 0))
                    if y not in lines_dict:
                        lines_dict[y] = []
                    lines_dict[y].append(char)
                
                # Sort lines by y-coordinate and build text
                for y in sorted(lines_dict.keys()):
                    line_chars = sorted(lines_dict[y], key=lambda c: c.get('x0', 0))
                    line_text = ''.join([c.get('text', '') for c in line_chars]).strip()
                    
                    if line_text and len(line_text) > 5:
                        # Check if any character in the line is bold
                        is_bold = any(is_bold_text(c) for c in line_chars)
                        formatted_lines.append({
                            'text': line_text,
                            'is_bold': is_bold
                        })
        
        # Method 3: Parse the concatenated text by looking for patterns
        if not formatted_lines:
            log_debug("🔍 Trying pattern-based parsing of concatenated text...")
            plain_text = page.extract_text()
            
            if plain_text:
                # Look for tariff codes in the text and split around them
                code_pattern = r'(\d{4}\.\d{1,3}(?:\.\d+)?)'
                parts = re.split(code_pattern, plain_text)
                
                current_line = ""
                for i, part in enumerate(parts):
                    if re.match(code_pattern, part):
                        # This is a code, start new line
                        if current_line.strip():
                            formatted_lines.append({
                                'text': current_line.strip(),
                                'is_bold': False
                            })
                        current_line = part
                    else:
                        current_line += part
                        # If line gets too long, it might contain multiple entries
                        if len(current_line) > 200:
                            # Try to split on common delimiters
                            subparts = re.split(r'(kg|u|t|free|\d+%)', current_line)
                            temp_line = ""
                            for subpart in subparts:
                                temp_line += subpart
                                if subpart.lower() in ['kg', 'u', 't'] or re.match(r'\d+%', subpart):
                                    # End of a tariff entry
                                    if temp_line.strip() and re.match(r'^\d{4}', temp_line.strip()):
                                        formatted_lines.append({
                                            'text': temp_line.strip(),
                                            'is_bold': False
                                        })
                                    temp_line = ""
                            current_line = temp_line
                
                # Add the last line
                if current_line.strip():
                    formatted_lines.append({
                        'text': current_line.strip(),
                        'is_bold': False
                    })
        
        # Method 4: Final fallback - try to extract individual words and reconstruct
        if not formatted_lines:
            log_debug("🔍 Trying word-based reconstruction...")
            words = page.extract_words()
            
            if words:
                # Group words by y-coordinate
                lines_dict = {}
                for word in words:
                    y = round(word['top'])
                    if y not in lines_dict:
                        lines_dict[y] = []
                    lines_dict[y].append(word)
                
                # Build lines from words
                for y in sorted(lines_dict.keys()):
                    line_words = sorted(lines_dict[y], key=lambda w: w['x0'])
                    line_text = ' '.join([w['text'] for w in line_words])
                    
                    if line_text.strip() and len(line_text) > 10:
                        is_bold = any(is_bold_text(w) for w in line_words)
                        formatted_lines.append({
                            'text': line_text.strip(),
                            'is_bold': is_bold
                        })
            
    except Exception as e:
        log_debug(f"❌ Error in text extraction: {str(e)}")
    
    # Filter and clean the results
    clean_lines = []
    for line_data in formatted_lines:
        text = line_data['text']
        # Skip header lines and very short lines
        if (len(text) > 10 and 
            not text.lower().startswith('heading') and
            not text.lower().startswith('schedule') and
            'statisticalrate' not in text.lower().replace(' ', '')):
            clean_lines.append(line_data)
    
    return clean_lines

def extract_duties_from_line(line_text):
    """Extract duty values from a line - handles tabular format"""
    duties = []
    
    # Look for the pattern: unit | duty1 | duty2 | duty3 | duty4 | duty5 | duty6
    # Split by multiple spaces or tabs to handle table structure
    parts = re.split(r'\s{2,}|\t+', line_text.strip())
    
    # Find duties after the unit (kg, u, t)
    unit_found = False
    for part in parts:
        part = part.strip()
        if not part:
            continue
            
        # Skip until we find the unit
        if part.lower() in ['kg', 'u', 't', 'l']:
            unit_found = True
            continue
            
        # After unit, collect duty values
        if unit_found:
            duty_pattern = r'^(\d+(?:\.\d+)?%?|free)$'
            if re.match(duty_pattern, part, re.IGNORECASE):
                duties.append(part)
            elif len(duties) < 6:  # Still need more duties
                duties.append("free")
    
    # Ensure we have exactly 6 duty columns
    while len(duties) < 6:
        duties.append("free")
    
    return duties[:6]

def process_pdf_page(page, page_num):
    """Process a single PDF page"""
    formatted_lines = extract_text_with_formatting(page)
    current_main_id = None
    page_main_count = 0
    page_sub_count = 0
    
    log_debug(f"\n📄 Processing Page {page_num} - Found {len(formatted_lines)} lines")
    
    # Debug: Show first few lines to understand the structure
    if formatted_lines:
        log_debug("🔍 Sample lines from page:")
        for i, line_data in enumerate(formatted_lines[:10]):  # Show more lines
            bold_indicator = "[BOLD]" if line_data['is_bold'] else "[NORMAL]"
            log_debug(f"  {i+1}: {bold_indicator} {line_data['text'][:120]}...")
    
    for line_data in formatted_lines:
        line = line_data['text']
        is_bold = line_data['is_bold']
        
        if not line.strip():
            continue
        
        # Look for main headings anywhere in the line (not just at start)
        main_codes = main_heading_pattern.findall(line)
        for code in main_codes:
            # Find the position of this code in the line
            code_pos = line.find(code)
            if code_pos >= 0:
                # Extract description after the code
                after_code = line[code_pos + len(code):].strip()
                
                # Look for description patterns
                desc_match = re.search(r'[-\s]*([^0-9kg%]+?)(?:\s*kg|\s*\d+%|\s*free|$)', after_code, re.IGNORECASE)
                if desc_match:
                    desc = desc_match.group(1).strip()
                    desc = re.sub(r'^[-\s:"]+|[-\s:"]+$', '', desc)  # Remove quotes, dashes, colons
                    desc_upper = desc.upper()
                    
                    if desc_upper and len(desc_upper) > 3:  # Must have meaningful description
                        try:
                            cursor.execute("""
                                INSERT INTO list_tarifs_main (code, description) 
                                VALUES (%s, %s)
                                ON DUPLICATE KEY UPDATE description=VALUES(description)
                            """, (code, desc_upper))
                            conn.commit()
                            
                            cursor.execute("SELECT id FROM list_tarifs_main WHERE code = %s", (code,))
                            result = cursor.fetchone()
                            if result:
                                current_main_id = result['id']
                                page_main_count += 1
                                log_debug(f"✓ MAIN HEADING: {code} - {desc_upper}")
                            
                        except Exception as e:
                            log_debug(f"❌ Error inserting main heading {code}: {str(e)}")
                            conn.rollback()
        
        # Look for subheadings/table rows
        sub_codes = subheading_pattern.findall(line)
        for code in sub_codes:
            if current_main_id:
                # Find this specific code instance in the line
                code_pattern = re.escape(code)
                match = re.search(f'({code_pattern})\\s*(\\d+)?\\s*(.+)', line)
                
                if match:
                    sequence = match.group(2) if match.group(2) else "0"
                    remaining = match.group(3)
                    
                    # Parse the remaining text for description, unit, and duties
                    # Look for unit (kg, u, t)
                    unit_match = re.search(r'\b(kg|u|t)\b', remaining, re.IGNORECASE)
                    unit = unit_match.group(1).lower() if unit_match else 'u'
                    
                    # Extract description (everything before duties/percentages)
                    desc_part = remaining
                    # Remove duty values from description
                    desc_part = re.sub(r'\b\d+%\b|\bfree\b|\b\d+c/kg\b', '', desc_part, flags=re.IGNORECASE)
                    desc_part = re.sub(r'\b(kg|u|t)\b.*$', '', desc_part, flags=re.IGNORECASE)
                    desc = desc_part.strip()
                    desc = re.sub(r'^[-\s:"]+|[-\s:"]+$', '', desc)
                    desc_lower = desc.lower()
                    
                    # Extract duty values
                    duty_matches = re.findall(r'(\d+(?:\.\d+)?%|free|\d+c/kg[^0-9]*)', remaining, re.IGNORECASE)
                    duties_clean = []
                    for duty in duty_matches[:6]:
                        duties_clean.append(clean_duty(duty))
                    
                    # Pad with "0" if needed
                    while len(duties_clean) < 6:
                        duties_clean.append("0")
                    
                    if desc_lower and len(desc_lower) > 2:  # Must have meaningful description
                        try:
                            cursor.execute("""
                                INSERT INTO list_tarifs_sub (
                                    tarif_main_id, code, description, statistical_unit,
                                    general, eu_uk, efta, sadc, mercosur, afcfta
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                ON DUPLICATE KEY UPDATE 
                                    description=VALUES(description),
                                    statistical_unit=VALUES(statistical_unit),
                                    general=VALUES(general),
                                    eu_uk=VALUES(eu_uk),
                                    efta=VALUES(efta),
                                    sadc=VALUES(sadc),
                                    mercosur=VALUES(mercosur),
                                    afcfta=VALUES(afcfta)
                            """, (
                                current_main_id, code, desc_lower, unit,
                                duties_clean[0], duties_clean[1], duties_clean[2],
                                duties_clean[3], duties_clean[4], duties_clean[5]
                            ))
                            conn.commit()
                            page_sub_count += 1
                            
                            duties_display = ' | '.join(duties_clean)
                            log_debug(f"  → {code} | {sequence} | {desc_lower} | {unit} | {duties_display}")
                            
                        except Exception as e:
                            log_debug(f"❌ Error inserting subheading {code}: {str(e)}")
                            conn.rollback()
    
    log_debug(f"📊 Page {page_num} Summary: {page_main_count} main headings, {page_sub_count} subheadings")
    return page_main_count, page_sub_count

# MAIN EXECUTION
total_main_count = 0
total_sub_count = 0

try:
    with pdfplumber.open(pdf_path) as pdf:
        log_debug(f"\n🚀 Starting PDF processing - {len(pdf.pages)} pages found")
        
        for page_num, page in enumerate(pdf.pages, 1):
            try:
                page_main, page_sub = process_pdf_page(page, page_num)
                total_main_count += page_main
                total_sub_count += page_sub
            except Exception as e:
                log_debug(f"❌ Error processing page {page_num}: {str(e)}")
                continue
                
except Exception as e:
    log_debug(f"❌ Error reading PDF: {str(e)}")

# Final database counts
try:
    cursor.execute("SELECT COUNT(*) as cnt FROM list_tarifs_main")
    db_main_count = cursor.fetchone()['cnt']
    cursor.execute("SELECT COUNT(*) as cnt FROM list_tarifs_sub")
    db_sub_count = cursor.fetchone()['cnt']
except Exception as e:
    db_main_count = db_sub_count = 0
    log_debug(f"❌ Error counting database entries: {str(e)}")

# Summary
log_debug("\n" + "="*50)
log_debug("🎯 FINAL SUMMARY")
log_debug("="*50)
log_debug(f"📄 Pages processed: {len(pdf.pages) if 'pdf' in locals() else 0}")
log_debug(f"📋 Main headings found: {total_main_count}")
log_debug(f"📝 Subheadings found: {total_sub_count}")
log_debug(f"💾 Main headings in DB: {db_main_count}")
log_debug(f"💾 Subheadings in DB: {db_sub_count}")
log_debug("="*50)

# Clean up
cursor.close()
conn.close()
debug_file.close()

print("\n" + "="*50)
print("✅ IMPORT COMPLETE")
print("="*50)
print(f"📋 Total MAIN HEADINGS: {db_main_count}")
print(f"📝 Total SUBHEADINGS: {db_sub_count}")
print("📝 Detailed log: 'tariff_import_debug.log'")
print("="*50)