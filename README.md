# SocialSlapDesktop
# SocialSlapDesktop

if program stops working just download fresh version from repository make sure you have dependencies installed though

sudo apt update && sudo apt install -y python3-pil

python3 -m pip install requests --break-system-packages

python3 -m pip install -U --pre yt-dlp --break-system-packages

sudo apt update
sudo apt install -y python3-tk

python -c "import tkinter; print('tk', tkinter.TkVersion)"

apt update && apt install -y python3-pip

pip install --break-system-packages -U yt-dlp

which yt-dlp

yt-dlp --version

if their is an error on yt-dip then:

sudo apt remove -y yt-dlp

apt update && apt install -y python3-pip

pip install --break-system-packages -U yt-dlp

if yt-dip isnt picking up put this in your terminal:

mkdir -p ~/.config/yt-dlp

echo "--cookies-from-browser firefox" > ~/.config/yt-dlp/config

echo "--sleep-requests 2" >> ~/.config/yt-dlp/config

sudo apt install -y ffmpeg nodejs

ffmpeg -version

if ffmpeg doesnt work but says its installed go into your terminal in the folder the program is located then paste in the code and press enter below you can also patch it with AI if you screenshot the issues itll walk you through the process.

cp *.py socialslap_backup.py
python3 -c '
import glob
for f in glob.glob("*.py"):
    if f == "socialslap_backup.py": continue
    s = open(f).read()
    old = "_FFMPEG_SYNC_ARGS = [\"-fps_mode\", \"cfr\"] if major >= 5 else [\"-vsync\", \"cfr\"]"
    new = "_FFMPEG_SYNC_ARGS = []"
    if old in s:
        open(f, "w").write(s.replace(old, new))
        print("Patched:", f)
'

pkill -f SocialSlap.py 2>/dev/null
python3 -c '
p = "SocialSlap.py"
s = open(p).read()
s = s.replace("\"-map_metadata\", \"-1\", ", "")
s = s.replace("\"-avoid_negative_ts\", \"make_zero\",", "")
s = s.replace("\"-profile:v\", \"main\", \"-level\", \"4.1\",", "")
open(p, "w").write(s)
print("Patched SocialSlap.py successfully!")
'

cd ~/Desktop/SocialSlapDesktop-main
pkill -f SocialSlap.py 2>/dev/null
cp socialslap_backup.py SocialSlap.py
rm -f ./cache/src_* ./cache/norm_* ./cache/meta_* /tmp/ffmpeg_debug.log

--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------

pip install -U yt-dlp --break-system-packages 2>/dev/null || yt-dlp -U


curl -fsSL https://ollama.com/install.sh | sh

ollama run llama3.2

ollama serve

to download type--- git clone https://github.com/leamentmiles-maker/SocialSlapDesktop.git

commands to start the application
in terminal type--- cd ~/Desktop/SocialSlapDesktop

to run the program type--- python SocialSlap.py 

if you would like to remove the program just type in

apt list --installed 2>/dev/null | grep program_name

sudo apt remove program_name

To remove its system-wide configuration files too:
sudo apt purge program_name

You can inspect active services with:
systemctl --type=service --state=running

And user services with:
systemctl --user --type=service



<img width="1920" height="1080" alt="Screenshot_2026-12-22_22_44_07" src="https://github.com/user-attachments/assets/44cc997e-cca3-4cde-98cd-37b2b53b351c" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_11_55" src="https://github.com/user-attachments/assets/7c652a5d-680e-4ca8-8084-532054a7a22a" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_12_12" src="https://github.com/user-attachments/assets/1282fa93-40db-478e-a9b3-daa1c522a745" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_12_14" src="https://github.com/user-attachments/assets/2af84f6e-fa8a-4a83-b007-90f274ec3a1a" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_12_16" src="https://github.com/user-attachments/assets/a1d8cd35-3f6c-47f9-affc-a82505ef886a" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_12_20" src="https://github.com/user-attachments/assets/4eee00a9-3867-420a-9bd7-f2159647809d" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_12_18" src="https://github.com/user-attachments/assets/066cbdcd-9a1e-45a4-8052-3cce6f09c611" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_12_17" src="https://github.com/user-attachments/assets/76919446-1c5b-441c-a710-5e41b3fc47ff" />
<img width="1920" height="1080" alt="Screenshot_2026-12-23_16_12_22" src="https://github.com/user-attachments/assets/e3918c2a-93a9-4be4-ac67-f31fadb54c33" />
