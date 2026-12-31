#!/usr/bin/env python3
"""Print the next pull-request build number from existing pr-<number> releases."""
from pathlib import Path
import json
import os
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import channel


def release_tags():
    repo = os.environ.get('GITHUB_REPOSITORY', 'speed-y/nuvio-pro-ps5')
    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    tags = []
    url = f'https://api.github.com/repos/{repo}/releases?per_page=100'
    while url:
        request = urllib.request.Request(url, headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'nuvio-pro-ps5',
        })
        if token:
            request.add_header('Authorization', 'Bearer ' + token)
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
            link = response.headers.get('Link', '')
        if not isinstance(payload, list):
            raise RuntimeError('GitHub release list was not an array')
        tags.extend(item.get('tag_name', '') for item in payload)
        url = ''
        for part in link.split(','):
            if 'rel="next"' in part:
                url = part[part.find('<') + 1:part.find('>')]
    return tags


def main():
    print(channel.next_build_number(release_tags()))


if __name__ == '__main__':
    main()
