from datetime import date, datetime, timezone


def calendar_text(value):
    value = str(value).replace('\r\n', '\n').replace('\r', '\n')
    return value.replace('\\', '\\\\').replace('\n', r'\n').replace(';', r'\;').replace(',', r'\,')


def fold_calendar_line(line):
    chunks = []
    chunk = ''
    length = 0
    for character in line:
        size = len(character.encode('utf-8'))
        if length + size > 75:
            chunks.append(chunk)
            chunk = ' '
            length = 1
        chunk += character
        length += size
    chunks.append(chunk)
    return '\r\n'.join(chunks)


def stay_calendar(booking_id, checkin, checkout, title, location):
    start = date.fromisoformat(checkin)
    end = date.fromisoformat(checkout)
    if end <= start:
        raise ValueError('Check-out must be after check-in')
    now = datetime.now(timezone.utc)
    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Traveller Stop//Stay calendar//EN',
        'CALSCALE:GREGORIAN',
        'BEGIN:VEVENT',
        f'UID:booking-{booking_id}@travellerstop.com',
        f'DTSTAMP:{now:%Y%m%dT%H%M%SZ}',
        f'DTSTART;VALUE=DATE:{start:%Y%m%d}',
        f'DTEND;VALUE=DATE:{end:%Y%m%d}',
        f'SUMMARY:{calendar_text(title)}',
        f'LOCATION:{calendar_text(location)}',
        'END:VEVENT',
        'END:VCALENDAR',
    ]
    return '\r\n'.join(fold_calendar_line(line) for line in lines) + '\r\n'
