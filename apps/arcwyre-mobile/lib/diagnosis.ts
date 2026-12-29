/**
 * Offline first-look diagnosis for a computer that will not start properly.
 * General troubleshooting guidance only: it never claims to know the cause,
 * and every path that changes a disk sends the user to the desktop, where
 * ARCWYRE Drive re-checks the drive before anything is written.
 */

export type Family = 'windows' | 'macos' | 'linux' | 'chromeos' | 'rescue';

export interface Symptom {
  id: string;
  label: string;
  detail: string;
}

export interface Assessment {
  symptom: string;
  headline: string;
  protectDataFirst: boolean;
  steps: string[];
  desktopTools: string[];
  suggestedFamilies: Family[];
  mediaHelps: boolean;
}

export const SYMPTOMS: Symptom[] = [
  { id: 'no_power', label: 'Nothing happens', detail: 'No lights, fans or sound when pressing power' },
  { id: 'no_display', label: 'Powers on, black screen', detail: 'Fans or lights, but nothing on the display' },
  { id: 'no_boot_device', label: '"No bootable device"', detail: 'Firmware says no boot device / operating system not found' },
  { id: 'windows_loop', label: 'Windows will not start', detail: 'Automatic Repair loop, blue screen at start, or restart loop' },
  { id: 'mac_no_start', label: 'Mac will not start', detail: 'Folder with a question mark, prohibitory sign, or stuck progress bar' },
  { id: 'chromebook', label: 'Chromebook says ChromeOS is missing or damaged', detail: 'Recovery screen on a Chromebook' },
  { id: 'disk_failing', label: 'Disk errors or clicking', detail: 'Clicking/grinding, SMART warnings, very slow file access, read errors' },
  { id: 'slow_or_infected', label: 'Starts, but broken or infected', detail: 'Very slow, unwanted software, or you want a clean reinstall' },
];

const BACKUP_TOOL = 'Recovery Center: find and verify backups before repair (read-only)';
const MEDIA_TOOL = 'Media Builder: verify an image and write recovery media to a USB drive';
const BOOT_REPAIR_TOOL = 'Recovery Center: Windows boot repair planning (plans and evidence only)';

export function assess(symptomId: string): Assessment {
  switch (symptomId) {
    case 'no_power':
      return {
        symptom: symptomId,
        headline: 'Power or hardware problem: recovery media cannot help until the computer powers on.',
        protectDataFirst: false,
        steps: [
          'Try a different outlet and the original charger; check the charger light if it has one.',
          'Laptop: unplug it, hold the power button for 30 seconds, plug in only the charger and try again.',
          'Desktop: check the power supply switch and cable at the back.',
          'Still nothing: this needs hardware service (power supply, battery or board).',
        ],
        desktopTools: [],
        suggestedFamilies: [],
        mediaHelps: false,
      };
    case 'no_display':
      return {
        symptom: symptomId,
        headline: 'Likely display, memory or graphics hardware, not the operating system.',
        protectDataFirst: false,
        steps: [
          'Connect an external monitor, or turn the brightness all the way up.',
          'Listen for beep codes or watch for a blinking light pattern and look it up for the exact model.',
          'Desktop: reseat the memory and the display cable; try another video output.',
          'If an external monitor shows a picture, the internal screen or its cable is the fault.',
        ],
        desktopTools: [],
        suggestedFamilies: [],
        mediaHelps: false,
      };
    case 'no_boot_device':
      return {
        symptom: symptomId,
        headline: 'The firmware cannot find a startable disk. Check whether the disk is detected before reinstalling anything.',
        protectDataFirst: true,
        steps: [
          'Open the firmware setup (often F2, Del or Esc at power-on) and check whether the internal disk is listed.',
          'Disk listed: check the boot order and the boot mode (UEFI vs legacy), then try again.',
          'Disk listed but still not starting: start from recovery media to repair or reinstall, after backing up.',
          'Disk not listed: the disk or its connection may have failed; recover data before replacing it.',
        ],
        desktopTools: [BACKUP_TOOL, BOOT_REPAIR_TOOL, MEDIA_TOOL],
        suggestedFamilies: ['windows', 'linux', 'rescue'],
        mediaHelps: true,
      };
    case 'windows_loop':
      return {
        symptom: symptomId,
        headline: 'Windows startup is damaged. Copy important files off before repair or reinstall.',
        protectDataFirst: true,
        steps: [
          'Let Windows Recovery offer Startup Repair and System Restore first; uninstall the latest update if offered.',
          'If files matter, back them up first: a Linux live USB or SystemRescue can copy them to another drive.',
          'Make Windows installation media on a healthy computer to repair or reinstall.',
          'If BitLocker asks for a recovery key, find it before going further. It is often saved in the Microsoft account used on that PC, or with your organization if it is a work computer.',
        ],
        desktopTools: [BACKUP_TOOL, BOOT_REPAIR_TOOL, MEDIA_TOOL],
        suggestedFamilies: ['windows', 'rescue'],
        mediaHelps: true,
      };
    case 'mac_no_start':
      return {
        symptom: symptomId,
        headline: 'macOS cannot find or load its system. Try the Mac\'s own recovery before making media.',
        protectDataFirst: true,
        steps: [
          'Apple silicon: hold the power button until startup options appear, then choose Options for macOS Recovery.',
          'Intel Mac: hold Command-R at startup for Recovery, or Option-Command-R for Internet Recovery.',
          'In Recovery, run Disk Utility First Aid, then reinstall macOS if needed (this keeps your files).',
          'If Recovery is unavailable, build a macOS installer on another Mac with ARCWYRE Drive.',
        ],
        desktopTools: [MEDIA_TOOL],
        suggestedFamilies: ['macos'],
        mediaHelps: true,
      };
    case 'chromebook':
      return {
        symptom: symptomId,
        headline: 'ChromeOS recovery media must match the exact Chromebook model (board name).',
        protectDataFirst: false,
        steps: [
          'Note the model code shown on the recovery screen.',
          'Recovery erases local data on the Chromebook; files synced to Google are kept.',
          'On a computer, ARCWYRE Drive checks the image against Google\'s feed for that exact board before writing.',
          'For a PC or Mac you want to turn into a Chromebook-like device, use ChromeOS Flex instead.',
        ],
        desktopTools: [MEDIA_TOOL],
        suggestedFamilies: ['chromeos'],
        mediaHelps: true,
      };
    case 'disk_failing':
      return {
        symptom: symptomId,
        headline: 'Stop using this disk. Every extra hour of use can make data recovery harder.',
        protectDataFirst: true,
        steps: [
          'Turn the computer off. Do not run repair tools that write to the disk.',
          'Copy the most important files first, to a different drive, from a live USB if the system will not start.',
          'If the data is critical and the disk clicks, consider a professional data recovery service before anything else.',
          'Replace the disk, then reinstall the operating system from verified media.',
        ],
        desktopTools: [BACKUP_TOOL, MEDIA_TOOL],
        suggestedFamilies: ['rescue', 'linux'],
        mediaHelps: true,
      };
    default:
      return {
        symptom: 'slow_or_infected',
        headline: 'A clean reinstall from verified media is the most reliable fix. Back up first.',
        protectDataFirst: true,
        steps: [
          'Back up your files and check the backup opens on another computer.',
          'Write down product keys and the apps you need to reinstall.',
          'Make installation media for the same operating system on a healthy computer.',
          'Reinstall, then restore files from the backup, not whole program folders.',
        ],
        desktopTools: [BACKUP_TOOL, MEDIA_TOOL],
        suggestedFamilies: ['windows', 'macos', 'linux'],
        mediaHelps: true,
      };
  }
}
