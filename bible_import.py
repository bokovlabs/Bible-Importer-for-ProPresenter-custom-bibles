from typing import Dict
import lxml.html
from os import listdir
import re
from lxml import etree as ElementTree
from lxml.etree import Element, SubElement, tostring
import os
import sys
from uuid import uuid4
import platform
import datetime
import shutil
from requests import get as _requests_get
import time
import html
import json
import click
import itertools
import zipfile
import io
import pathlib
import string
from tqdm import tqdm
from prompt_toolkit import prompt
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.shortcuts import radiolist_dialog

# The chapter-reading functions are shared with the Bible Importer app (lpbibles/biblecom_html.py).
from lpbibles.biblecom_html import (decode_yves_bytes, parse_chapter, parse_verse_numbers, parse_paragraph,
                                    parse_header, cleanup_verse_contents)
from lpbibles.biblecom_pp import toxml, construct_metadataxmls
# Reading and writing ProPresenter's list is shared with the app too, so a list this tool cannot read is left
# alone (it used to be replaced by a list with only the new Bible in it) and the old list is kept as a copy.
from lpbibles.export_pp import parse_installed
from lpbibles.model import BibleError
from lpbibles.windows_helper import add_entries, _backup

headers = {
    "Referer": "https://bible.com/",
    "Origin": "https://bible.com",
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36"
}

def get(url, **kwargs):
    """requests.get with a time limit, so a server that does not answer cannot hang the tool for ever."""
    kwargs.setdefault("timeout", (10, 60))
    return _requests_get(url, **kwargs)

download_folder = "download"
output_folder = "output"

def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    try:
        # PyInstaller creates a temp folder and stores path in _MEIPASS
        base_path = sys._MEIPASS
    except Exception:
        # next to this file (not the folder the tool was started from)
        base_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Resources")

    return os.path.join(base_path, relative_path)

def retrieve_bibles_for_language(lang):
    bibles_resp = get(f"https://www.bible.com/api/bible/versions?language_tag={lang}&type=all", headers=headers)
    bible_list_json = bibles_resp.json()
    available_bibles = { x['id']:x for x in bible_list_json["response"]["data"]["versions"]}

    return available_bibles

def read_yves_file(file_name):
	with open(file_name, 'rb') as handle:
		arrayOfByte = handle.read()
		return decode_yves_bytes(arrayOfByte)

class PromptCompleter(Completer):

    def __init__(self, options: Dict[str, str]):
        self._options = options

    def get_completions(self, document, complete_event):
        word_before_cursor = document.get_word_before_cursor()
        for display_text, value in self._options.items():
            if word_before_cursor.lower() in display_text.lower():
                yield Completion(display_text, start_position=-len(word_before_cursor), display_meta=value)


def choose_language():

    languages = get("https://www.bible.com/api/bible/configuration")
    langs = languages.json()
    lang_versions = langs["response"]["data"]["default_versions"]

    def gen_name(lang_version):
        local_name = lang_version["local_name"]
        name = lang_version["name"]
        return local_name if local_name == name else f"{local_name} ({name})"

    prompt_options = {gen_name(x): x["language_tag"] for x in lang_versions }

    print("Choose the language you want to retrieve")
    while True:
        choice = prompt('Type to filter: ', completer=PromptCompleter(prompt_options))
        lang_code = next((x[1] for x in prompt_options.items() if x[0].lower() == choice.lower()), None)
        if lang_code is not None:
            return lang_code

        print("Please select a valid language from the list. Press TAB to select.")

def retrieve_api_id():
    landing_page_response = get("https://www.bible.com")
    html_page = lxml.html.fromstring(landing_page_response.text)
    next_data_script = html_page.xpath("//script[@id='__NEXT_DATA__']")
    next_data = json.loads(next_data_script[0].text)
    api_id = next_data["buildId"]

    return api_id

def download_bible_chapters(location, selected_bible_id, selected_bible_abbr, bible_metadata):
    offline_location = bible_metadata.get("offline", None)

    # Download bible using offline yves files
    if offline_location is not None:
        offline_url = offline_location["url"]
        response = get(f"https:{offline_url}")
        zip_file = zipfile.ZipFile(io.BytesIO(response.content))
        yves_zip = os.path.join(location, "yves")
        zip_file.extractall(yves_zip)

        for yves_chapter_file in tqdm(pathlib.Path(yves_zip).rglob("*.yves"), desc="Decode Yves files to HTML"):
            decoded_data = read_yves_file(yves_chapter_file)
            chapter_name = yves_chapter_file.parent.name
            chapter_num = yves_chapter_file.name.split(".")[0]

            chapter_identifier = f"{chapter_name}.{chapter_num}"
            with open(os.path.join(location, chapter_identifier), "w", encoding='utf-8') as file:
                file.writelines(decoded_data)
    else:
        #  Download bible per page
        next = bible_metadata["books"][0]["chapters"][0]["usfm"]
        retries = 5
        book_names = {}
        api_id = retrieve_api_id()

        while next is not None:
            try:
                print(f"Retrieving bible chapter: {next}".ljust(40), end="\r", flush=True)

                url = f"https://www.bible.com/_next/data/{api_id}/en/bible/{selected_bible_id}/{next}.{selected_bible_abbr}.json"
                res = get(url, headers=headers)
                data = res.json()

                if "__N_REDIRECT" in data["pageProps"] or data["pageProps"]["chapterInfo"] is None:
                    res = get(f"{url}?version={selected_bible_id}&usfm={next}.{selected_bible_abbr}")
                    data = res.json()

                filename = data["pageProps"]["params"]["usfm"]
                contents = data["pageProps"]["chapterInfo"]["content"]

                human_book_name: str = data['pageProps']['chapterInfo']["reference"]["human"]
                book_code = next[:3]
                book_names[book_code] = human_book_name.rsplit(' ', 1)[0]

                with open(os.path.join(location, filename), "w", encoding='utf-8') as file:
                    file.writelines(html.unescape(contents))

                nextObj = data["pageProps"]["chapterInfo"]["next"]
                next = nextObj["usfm"][0] if nextObj is not None else None

                #time.sleep(.5)
            except Exception:       # (not Ctrl+C: that must stop the tool at once)
                retries -= 1
                if retries > 0:
                    time.sleep(5)
                else:
                    raise

def process_bible_files(location, usx_folder):
    all_chapters_data = {}
    # find valid chapter files
    chapter_files = [f for f in listdir(location) if re.match("[A-Z0-9]{3}\.\d+", f)]
    # sort chapters numerically, for OSX users
    chapter_files.sort(key=lambda x: int(x.split(".")[1]))

    for filename in chapter_files:
        file_location = os.path.join(location, filename)

        with open(file_location, "r", encoding='utf-8') as handle:
            book_code = filename[:3]

            chapter_data = all_chapters_data.get(book_code, [])
            chapter_data.append(handle.read())
            all_chapters_data[book_code] = chapter_data

    iterations = tqdm(all_chapters_data.items(), desc="Chapter")
    for book_code, chapters in iterations:
        iterations.set_description(book_code)
        # Create the root element
        usx = Element('usx', version='2.0')
        SubElement(usx, 'book', code=book_code).text = book_code

        for chapter in tqdm(chapters, leave=False):
            tree = lxml.html.fromstring(chapter)
            chapter_el = tree.xpath("//*[contains(@class, 'chapter')]")[0]
            parse_chapter(usx, chapter_el)

        output_location = os.path.join(usx_folder, book_code + ".usx")
        # Writing to USX file
        with open(output_location, 'wb') as file:
            file.write(toxml(usx))

def retrieve_bible_metadata(book_id):
    book_metadata_resp = get(f"https://nodejs.bible.com/api/bible/version/3.3?id={book_id}")
    return book_metadata_resp.json()

def move_rvbible_propresenter_folder(rvbible_loc):
    system_str = platform.system()
    _, filename = os.path.split(rvbible_loc)

    if system_str == 'Windows':
        program_data = os.getenv('PROGRAMDATA')
        propresenter_bible_location = os.path.join(program_data, 'RenewedVision\ProPresenter\Bibles\sideload')
        os.makedirs(propresenter_bible_location, exist_ok=True)
    elif system_str == 'Darwin':
        # Prefer new per-user path; fall back to legacy system path
        rvbibles_rel_path = os.path.join('Library', 'Application Support', 'RenewedVision', 'RVBibles', 'v2')
        new_path = os.path.join(os.path.expanduser('~'), rvbibles_rel_path)
        old_path = os.path.join(os.sep, rvbibles_rel_path)

        for candidate in (new_path, old_path):
            if os.path.exists(candidate):
                propresenter_bible_location = candidate
                break
        else:
            # Default to new per-user path if neither exists
            propresenter_bible_location = new_path
            os.makedirs(propresenter_bible_location, exist_ok=True)
    else:
        raise Exception("Unable to determine operating system, please copy the bible manually")

    new_file_loc = os.path.join(propresenter_bible_location, filename)
    shutil.copyfile(rvbible_loc, new_file_loc)

def overwrite_free_bible(bible_folder):
    program_data = os.getenv('PROGRAMDATA')
    def parse_bible_meta(bible_meta_string):
        splitted = bible_meta_string.split('|')
        return { "id": splitted[0], "abbreviation": splitted[1], "translation": splitted[2], "bible_format": splitted[3] }
    
    with open(resource_path("available_bibles.json"), "r", encoding='utf-8') as free_bibles:
        free_bibles_txt = free_bibles.read()
        free_bibles_json = json.loads(free_bibles_txt)

    propresenter_bible_location = os.path.join(program_data, 'RenewedVision\ProPresenter\Bibles')
    bible_data_propref_loc = os.path.join(propresenter_bible_location, "BibleData.proPref")

    bibledata_json = []
    bible_metadatas = []
    if not os.path.isfile(bible_data_propref_loc):
        raise SystemExit("ProPresenter's Bible list (BibleData.proPref) was not found. Open ProPresenter once, then try again. Nothing was changed.")
    if os.path.isfile(bible_data_propref_loc):
        # reading and parsing of BibleData.proPref - on Windows this stores the bible locations in the folder
        try:
            with open(bible_data_propref_loc, "rb") as bibledata_handle:
                bibledata_contents = bibledata_handle.read().decode("utf-8")
            if bibledata_contents.strip():
                bibledata_json = [value for _literal, value in parse_installed(bibledata_contents)[2]]
        except (OSError, ValueError, BibleError):
            raise SystemExit("ProPresenter's Bible list (BibleData.proPref) could not be read, so nothing was changed.")
        bible_metadatas = [parse_bible_meta(x) for x in bibledata_json if x.count('|') >= 3]

        # determine which abbreviations are in use to give them back
        used_abbreviations = set(x["abbreviation"] for x in bible_metadatas)
        prompt_options = {f'{x["language"]} - {x["name"]}': x["displayAbbreviation"] for x in free_bibles_json if x["internalAbbreviation"] not in used_abbreviations}
        print("Which translation would you like to overwrite?")
        print("Choose wisely - Please mind that you will not be able to use this translation anymore!")

        while True:
           choice = prompt('Type to filter: ', completer=PromptCompleter(prompt_options))
           choice_abbr = next((x[1] for x in prompt_options.items() if x[0].lower() == choice.lower() or x[1].lower() == choice.lower()), None)
           choice_biblemeta = next((x for x in free_bibles_json if x["displayAbbreviation"].lower() == str(choice_abbr).lower()), None)
           if choice_abbr is not None and choice_biblemeta is not None:
               break

           print("Please select one of the abbreviations from the list")

        overwrite_abbr = choice_biblemeta["internalAbbreviation"]

        # 1. Generate a new folder to store the bible in
        folder_id = str(uuid4())
        new_bible_folder = os.path.join(propresenter_bible_location, folder_id)
        shutil.move(bible_folder, new_bible_folder)

        # 2. Adjust metadata such that the abbreviation matches the one we are to overwrite
        rvmetadata = os.path.join(new_bible_folder, "rvmetadata.xml")
        xtree = ElementTree.parse(rvmetadata)
        abbr_tag = xtree.xpath("//abbreviation")[0]
        name = xtree.xpath("//name")[0].text
        abbr_tag.text = overwrite_abbr

        with open(rvmetadata, 'wb') as rvmetadata_handle:
            rvmetadata_handle.write(toxml(xtree))

        # 3. Update the BibleData.proPref
        #    Only the end of the list changes; the list as it was is kept as BibleData.proPref.old (or .old-2…),
        #    and the new list replaces the old one in one step.
        bible_data_entry = '|'.join([folder_id, overwrite_abbr, name, "1"])
        bibledata_contents_new = add_entries(bibledata_contents, [bible_data_entry])
        backup = _backup(pathlib.Path(bible_data_propref_loc))
        print(f"The list as it was is kept as {backup.name}")
        part = bible_data_propref_loc + ".part"
        with open(part, "wb") as bibledata_handle:
            bibledata_handle.write(bibledata_contents_new.encode("utf-8"))
        os.replace(part, bible_data_propref_loc)

if __name__ == '__main__':
    os.makedirs(download_folder, exist_ok=True)

    click.echo("Which language would you want to download?")
    language = choose_language()
    available_bibles = retrieve_bibles_for_language(language)
    options_response_str = '\n'.join([f"{x['id']}: {x['local_title']} ({x['local_abbreviation']})" for x in available_bibles.values()])

    print(options_response_str)

    selected_bible_id = click.prompt("Please select the number above to download the scripture", type=int)
    selected_bible = available_bibles[selected_bible_id]
    selected_bible_abbeviation = selected_bible['local_abbreviation']

    print("Retrieve bible metadata")
    bible_metadata = retrieve_bible_metadata(selected_bible_id)

    # perform bible download
    location = os.path.join(download_folder, selected_bible_abbeviation)
    download_required = not os.path.exists(location) or click.confirm(f"It appears that there is already a download folder for bible {selected_bible_abbeviation}. Are you sure you want to download the bible contents?")
    
    if download_required:
        os.makedirs(location, exist_ok=True)

        print(f"Starting download {selected_bible['local_title']}")
        download_bible_chapters(location, selected_bible_id, selected_bible_abbeviation, bible_metadata)

    output_folder = os.path.join(output_folder, selected_bible_abbeviation)
    usx_folder = os.path.join(output_folder, "USX_1")
    os.makedirs(usx_folder, exist_ok=True)

    # process downloaded bible files to ProPresenter RVBible format
    print("Converting chapters to valid USX format")
    process_bible_files(location, usx_folder)
    construct_metadataxmls(output_folder, bible_metadata)


    dialog = radiolist_dialog(
            "ProPresenter for Windows has two options to load bibles",
             "1. Overwriting a free bible (Recommended) - The bible that was just downloaded will overwrite this Bible\n2. Sideloading the Bible (Only for advanced users) - This will make sure ProPresenter will load the Bible upon startup. Disadvantages are; potential disk storage leaks and existing bibles might go missing.",
             values=[(1,'Overwrite (recommended)'), (0,'Sideload')])
    if platform.system() == "Windows" and dialog.run() == 1:
            overwrite_free_bible(output_folder)
    else:
        # create zip of bible files
        zip_location = os.path.join(output_folder, f"../{selected_bible_abbeviation}.rvbible")
        shutil.make_archive(zip_location, 'zip', output_folder)
        rvbible_location = shutil.move(zip_location + ".zip", zip_location)

        print("Moving bible to ProPresenter directory")

        move_rvbible_propresenter_folder(rvbible_location)

    print("Done! Please restart ProPresenter and check if the bible is correctly installed.")
    input("Press enter to close...")