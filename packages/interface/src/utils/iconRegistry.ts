// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Curated MUI icon registry for dynamic icon lookup by name string.
 *
 * Read through `getMuiIcon` (`utils/icons.ts`), which resolves template /
 * domain / tool icon names at runtime. Components that reference a specific
 * icon statically should still `import Foo from '@mui/icons-material/Foo'`
 * directly — this registry is only for name-string lookup.
 *
 * Each name stands for its `Outlined` variant, the stroked look used across
 * the app; the filled one is not bundled.
 *
 * Adding a new icon: one `import` line (the Outlined file under the plain
 * name) and one entry in `ICON_REGISTRY`. Every icon the shipped packs and
 * tools name must be here: `__tests__/iconRegistry.test.ts` reads them. An
 * ESLint rule bans the barrel import (`from '@mui/icons-material'`) to prevent
 * silent bundle bloat.
 */

import type { SvgIconComponent } from '@mui/icons-material';
import Accessibility from '@mui/icons-material/AccessibilityOutlined';
import Accessible from '@mui/icons-material/AccessibleOutlined';
import AccountBalance from '@mui/icons-material/AccountBalanceOutlined';
import AccountTree from '@mui/icons-material/AccountTreeOutlined';
import Add from '@mui/icons-material/AddOutlined';
import AddLocationAlt from '@mui/icons-material/AddLocationAltOutlined';
import AllInclusive from '@mui/icons-material/AllInclusiveOutlined';
import AltRoute from '@mui/icons-material/AltRouteOutlined';
import Api from '@mui/icons-material/ApiOutlined';
import Architecture from '@mui/icons-material/ArchitectureOutlined';
import ArrowBack from '@mui/icons-material/ArrowBackOutlined';
import ArrowForward from '@mui/icons-material/ArrowForwardOutlined';
import Article from '@mui/icons-material/ArticleOutlined';
import Assessment from '@mui/icons-material/AssessmentOutlined';
import Assignment from '@mui/icons-material/AssignmentOutlined';
import AssignmentInd from '@mui/icons-material/AssignmentIndOutlined';
import AttachMoney from '@mui/icons-material/AttachMoneyOutlined';
import AutoAwesome from '@mui/icons-material/AutoAwesomeOutlined';
import AutoFixHigh from '@mui/icons-material/AutoFixHighOutlined';
import Autorenew from '@mui/icons-material/AutorenewOutlined';
import Badge from '@mui/icons-material/BadgeOutlined';
import Balance from '@mui/icons-material/BalanceOutlined';
import Biotech from '@mui/icons-material/BiotechOutlined';
import Block from '@mui/icons-material/BlockOutlined';
import Bolt from '@mui/icons-material/BoltOutlined';
import Bookmark from '@mui/icons-material/BookmarkOutlined';
import Brush from '@mui/icons-material/BrushOutlined';
import BugReport from '@mui/icons-material/BugReportOutlined';
import Build from '@mui/icons-material/BuildOutlined';
import Business from '@mui/icons-material/BusinessOutlined';
import Calculate from '@mui/icons-material/CalculateOutlined';
import CalendarMonth from '@mui/icons-material/CalendarMonthOutlined';
import CallMade from '@mui/icons-material/CallMadeOutlined';
import CallSplit from '@mui/icons-material/CallSplitOutlined';
import Campaign from '@mui/icons-material/CampaignOutlined';
import Category from '@mui/icons-material/CategoryOutlined';
import Celebration from '@mui/icons-material/CelebrationOutlined';
import Chat from '@mui/icons-material/ChatOutlined';
import CheckCircle from '@mui/icons-material/CheckCircleOutlined';
import ChildCare from '@mui/icons-material/ChildCareOutlined';
import Church from '@mui/icons-material/ChurchOutlined';
import Circle from '@mui/icons-material/CircleOutlined';
import Class from '@mui/icons-material/ClassOutlined';
import Cloud from '@mui/icons-material/CloudOutlined';
import Code from '@mui/icons-material/CodeOutlined';
import ColorLens from '@mui/icons-material/ColorLensOutlined';
import CompareArrows from '@mui/icons-material/CompareArrowsOutlined';
import ConnectWithoutContact from '@mui/icons-material/ConnectWithoutContactOutlined';
import Construction from '@mui/icons-material/ConstructionOutlined';
import ContactPhone from '@mui/icons-material/ContactPhoneOutlined';
import ContentCopy from '@mui/icons-material/ContentCopyOutlined';
import Coronavirus from '@mui/icons-material/CoronavirusOutlined';
import CorporateFare from '@mui/icons-material/CorporateFareOutlined';
import Create from '@mui/icons-material/CreateOutlined';
import DataObject from '@mui/icons-material/DataObjectOutlined';
import DeleteOutline from '@mui/icons-material/DeleteOutlineOutlined';
import Description from '@mui/icons-material/DescriptionOutlined';
import DirectionsCar from '@mui/icons-material/DirectionsCarOutlined';
import Diversity3 from '@mui/icons-material/Diversity3Outlined';
import Dns from '@mui/icons-material/DnsOutlined';
import Download from '@mui/icons-material/DownloadOutlined';
import Draw from '@mui/icons-material/DrawOutlined';
import Edit from '@mui/icons-material/EditOutlined';
import Elderly from '@mui/icons-material/ElderlyOutlined';
import Email from '@mui/icons-material/EmailOutlined';
import EmojiEvents from '@mui/icons-material/EmojiEventsOutlined';
import EmojiObjects from '@mui/icons-material/EmojiObjectsOutlined';
import ErrorOutline from '@mui/icons-material/ErrorOutlineOutlined';
import Event from '@mui/icons-material/EventOutlined';
import ExitToApp from '@mui/icons-material/ExitToAppOutlined';
import Explore from '@mui/icons-material/ExploreOutlined';
import Extension from '@mui/icons-material/ExtensionOutlined';
import Face from '@mui/icons-material/FaceOutlined';
import FactCheck from '@mui/icons-material/FactCheckOutlined';
import Factory from '@mui/icons-material/FactoryOutlined';
import FamilyRestroom from '@mui/icons-material/FamilyRestroomOutlined';
import Favorite from '@mui/icons-material/FavoriteOutlined';
import FileDownload from '@mui/icons-material/FileDownloadOutlined';
import FitnessCenter from '@mui/icons-material/FitnessCenterOutlined';
import Flag from '@mui/icons-material/FlagOutlined';
import FolderOpen from '@mui/icons-material/FolderOpenOutlined';
import FormatListNumbered from '@mui/icons-material/FormatListNumberedOutlined';
import FormatQuote from '@mui/icons-material/FormatQuoteOutlined';
import Forum from '@mui/icons-material/ForumOutlined';
import Foundation from '@mui/icons-material/FoundationOutlined';
import Functions from '@mui/icons-material/FunctionsOutlined';
import Gavel from '@mui/icons-material/GavelOutlined';
import GppBad from '@mui/icons-material/GppBadOutlined';
import GppMaybe from '@mui/icons-material/GppMaybeOutlined';
import GpsFixed from '@mui/icons-material/GpsFixedOutlined';
import Grid3x3 from '@mui/icons-material/Grid3x3Outlined';
import GridView from '@mui/icons-material/GridViewOutlined';
import Groups from '@mui/icons-material/GroupsOutlined';
import Handshake from '@mui/icons-material/HandshakeOutlined';
import Healing from '@mui/icons-material/HealingOutlined';
import HeartBroken from '@mui/icons-material/HeartBrokenOutlined';
import Help from '@mui/icons-material/HelpOutlined';
import HistoryEdu from '@mui/icons-material/HistoryEduOutlined';
import Home from '@mui/icons-material/HomeOutlined';
import HowToVote from '@mui/icons-material/HowToVoteOutlined';
import Http from '@mui/icons-material/HttpOutlined';
import Hub from '@mui/icons-material/HubOutlined';
import Inbox from '@mui/icons-material/InboxOutlined';
import InsertDriveFile from '@mui/icons-material/InsertDriveFileOutlined';
import Insights from '@mui/icons-material/InsightsOutlined';
import Inventory from '@mui/icons-material/InventoryOutlined';
import Inventory2 from '@mui/icons-material/Inventory2Outlined';
import Label from '@mui/icons-material/LabelOutlined';
import Layers from '@mui/icons-material/LayersOutlined';
import LibraryBooks from '@mui/icons-material/LibraryBooksOutlined';
import Lightbulb from '@mui/icons-material/LightbulbOutlined';
import Link from '@mui/icons-material/LinkOutlined';
import ListAlt from '@mui/icons-material/ListAltOutlined';
import LocalHospital from '@mui/icons-material/LocalHospitalOutlined';
import LocationCity from '@mui/icons-material/LocationCityOutlined';
import Lock from '@mui/icons-material/LockOutlined';
import ManageAccounts from '@mui/icons-material/ManageAccountsOutlined';
import Map from '@mui/icons-material/MapOutlined';
import Medication from '@mui/icons-material/MedicationOutlined';
import Memory from '@mui/icons-material/MemoryOutlined';
import MenuBook from '@mui/icons-material/MenuBookOutlined';
import MergeType from '@mui/icons-material/MergeTypeOutlined';
import MilitaryTech from '@mui/icons-material/MilitaryTechOutlined';
import MonitorHeart from '@mui/icons-material/MonitorHeartOutlined';
import Newspaper from '@mui/icons-material/NewspaperOutlined';
import Numbers from '@mui/icons-material/NumbersOutlined';
import Output from '@mui/icons-material/OutputOutlined';
import Palette from '@mui/icons-material/PaletteOutlined';
import Pattern from '@mui/icons-material/PatternOutlined';
import Payments from '@mui/icons-material/PaymentsOutlined';
import People from '@mui/icons-material/PeopleOutlined';
import Person from '@mui/icons-material/PersonOutlined';
import PersonAdd from '@mui/icons-material/PersonAddOutlined';
import PersonOff from '@mui/icons-material/PersonOffOutlined';
import PersonOutline from '@mui/icons-material/PersonOutlineOutlined';
import Pets from '@mui/icons-material/PetsOutlined';
import PinDrop from '@mui/icons-material/PinDropOutlined';
import Place from '@mui/icons-material/PlaceOutlined';
import PlayArrow from '@mui/icons-material/PlayArrowOutlined';
import Policy from '@mui/icons-material/PolicyOutlined';
import Psychology from '@mui/icons-material/PsychologyOutlined';
import Public from '@mui/icons-material/PublicOutlined';
import Publish from '@mui/icons-material/PublishOutlined';
import Quiz from '@mui/icons-material/QuizOutlined';
import RateReview from '@mui/icons-material/RateReviewOutlined';
import Receipt from '@mui/icons-material/ReceiptOutlined';
import RecordVoiceOver from '@mui/icons-material/RecordVoiceOverOutlined';
import RemoveRedEye from '@mui/icons-material/RemoveRedEyeOutlined';
import Reply from '@mui/icons-material/ReplyOutlined';
import ReportProblem from '@mui/icons-material/ReportProblemOutlined';
import Rule from '@mui/icons-material/RuleOutlined';
import RuleFolder from '@mui/icons-material/RuleFolderOutlined';
import Scale from '@mui/icons-material/ScaleOutlined';
import School from '@mui/icons-material/SchoolOutlined';
import Science from '@mui/icons-material/ScienceOutlined';
import Search from '@mui/icons-material/SearchOutlined';
import Security from '@mui/icons-material/SecurityOutlined';
import SentimentDissatisfied from '@mui/icons-material/SentimentDissatisfiedOutlined';
import Settings from '@mui/icons-material/SettingsOutlined';
import SettingsInputAntenna from '@mui/icons-material/SettingsInputAntennaOutlined';
import Share from '@mui/icons-material/ShareOutlined';
import Shield from '@mui/icons-material/ShieldOutlined';
import Speed from '@mui/icons-material/SpeedOutlined';
import Star from '@mui/icons-material/StarOutlined';
import Storage from '@mui/icons-material/StorageOutlined';
import Straighten from '@mui/icons-material/StraightenOutlined';
import SubdirectoryArrowRight from '@mui/icons-material/SubdirectoryArrowRightOutlined';
import SwapHoriz from '@mui/icons-material/SwapHorizOutlined';
import SwapVert from '@mui/icons-material/SwapVertOutlined';
import SyncAlt from '@mui/icons-material/SyncAltOutlined';
import Tag from '@mui/icons-material/TagOutlined';
import TempleHindu from '@mui/icons-material/TempleHinduOutlined';
import Terminal from '@mui/icons-material/TerminalOutlined';
import Terrain from '@mui/icons-material/TerrainOutlined';
import TextFields from '@mui/icons-material/TextFieldsOutlined';
import ThumbDown from '@mui/icons-material/ThumbDownOutlined';
import ThumbUp from '@mui/icons-material/ThumbUpOutlined';
import Timeline from '@mui/icons-material/TimelineOutlined';
import Topic from '@mui/icons-material/TopicOutlined';
import TouchApp from '@mui/icons-material/TouchAppOutlined';
import Transform from '@mui/icons-material/TransformOutlined';
import Translate from '@mui/icons-material/TranslateOutlined';
import TrendingDown from '@mui/icons-material/TrendingDownOutlined';
import TrendingUp from '@mui/icons-material/TrendingUpOutlined';
import Tune from '@mui/icons-material/TuneOutlined';
import Update from '@mui/icons-material/UpdateOutlined';
import Verified from '@mui/icons-material/VerifiedOutlined';
import VerifiedUser from '@mui/icons-material/VerifiedUserOutlined';
import ViewModule from '@mui/icons-material/ViewModuleOutlined';
import Visibility from '@mui/icons-material/VisibilityOutlined';
import Wallpaper from '@mui/icons-material/WallpaperOutlined';
import Warning from '@mui/icons-material/WarningOutlined';
import Waves from '@mui/icons-material/WavesOutlined';
import Widgets from '@mui/icons-material/WidgetsOutlined';
import Work from '@mui/icons-material/WorkOutlined';

/** Icon by plain name (`Person`, not `PersonOutlined`). */
export const ICON_REGISTRY: Record<string, SvgIconComponent> = {
  Accessibility,
  Accessible,
  AccountBalance,
  AccountTree,
  Add,
  AddLocationAlt,
  AllInclusive,
  AltRoute,
  Api,
  Architecture,
  ArrowBack,
  ArrowForward,
  Article,
  Assessment,
  Assignment,
  AssignmentInd,
  AttachMoney,
  AutoAwesome,
  AutoFixHigh,
  Autorenew,
  Badge,
  Balance,
  Biotech,
  Block,
  Bolt,
  Bookmark,
  Brush,
  BugReport,
  Build,
  Business,
  Calculate,
  CalendarMonth,
  CallMade,
  CallSplit,
  Campaign,
  Category,
  Celebration,
  Chat,
  CheckCircle,
  ChildCare,
  Church,
  Circle,
  Class,
  Cloud,
  Code,
  ColorLens,
  CompareArrows,
  ConnectWithoutContact,
  Construction,
  ContactPhone,
  ContentCopy,
  Coronavirus,
  CorporateFare,
  Create,
  DataObject,
  DeleteOutline,
  Description,
  DirectionsCar,
  Diversity3,
  Dns,
  Download,
  Draw,
  Edit,
  Elderly,
  Email,
  EmojiEvents,
  EmojiObjects,
  ErrorOutline,
  Event,
  ExitToApp,
  Explore,
  Extension,
  Face,
  FactCheck,
  Factory,
  FamilyRestroom,
  Favorite,
  FileDownload,
  FitnessCenter,
  Flag,
  FolderOpen,
  FormatListNumbered,
  FormatQuote,
  Forum,
  Foundation,
  Functions,
  Gavel,
  GppBad,
  GppMaybe,
  GpsFixed,
  Grid3x3,
  GridView,
  Groups,
  Handshake,
  Healing,
  HeartBroken,
  Help,
  HistoryEdu,
  Home,
  HowToVote,
  Http,
  Hub,
  Inbox,
  InsertDriveFile,
  Insights,
  Inventory,
  Inventory2,
  Label,
  Layers,
  LibraryBooks,
  Lightbulb,
  Link,
  ListAlt,
  LocalHospital,
  LocationCity,
  Lock,
  ManageAccounts,
  Map,
  Medication,
  Memory,
  MenuBook,
  MergeType,
  MilitaryTech,
  MonitorHeart,
  Newspaper,
  Numbers,
  Output,
  Palette,
  Pattern,
  Payments,
  People,
  Person,
  PersonAdd,
  PersonOff,
  PersonOutline,
  Pets,
  PinDrop,
  Place,
  PlayArrow,
  Policy,
  Psychology,
  Public,
  Publish,
  Quiz,
  RateReview,
  Receipt,
  RecordVoiceOver,
  RemoveRedEye,
  Reply,
  ReportProblem,
  Rule,
  RuleFolder,
  Scale,
  School,
  Science,
  Search,
  Security,
  SentimentDissatisfied,
  Settings,
  SettingsInputAntenna,
  Share,
  Shield,
  Speed,
  Star,
  Storage,
  Straighten,
  SubdirectoryArrowRight,
  SwapHoriz,
  SwapVert,
  SyncAlt,
  Tag,
  TempleHindu,
  Terminal,
  Terrain,
  TextFields,
  ThumbDown,
  ThumbUp,
  Timeline,
  Topic,
  TouchApp,
  Transform,
  Translate,
  TrendingDown,
  TrendingUp,
  Tune,
  Update,
  Verified,
  VerifiedUser,
  ViewModule,
  Visibility,
  Wallpaper,
  Warning,
  Waves,
  Widgets,
  Work,
};

/** Curated icon categories shown by TemplateIconPicker. Each name must be
 *  present in `ICON_REGISTRY`; the picker resolves components from there. */
export const PICKER_CURATED_ICONS: Record<string, string[]> = {
  'People': ['Person', 'People', 'Groups', 'Face', 'FamilyRestroom'],
  'Organizations': ['Business', 'AccountBalance', 'School', 'LocalHospital', 'CorporateFare'],
  'Places': ['Place', 'Public', 'LocationCity', 'Home', 'Terrain', 'Flag', 'Map'],
  'Events': ['Event', 'CalendarMonth', 'Campaign', 'Celebration'],
  'Documents': ['Article', 'Description', 'MenuBook', 'LibraryBooks', 'Newspaper'],
  'Science': ['Science', 'Biotech', 'Coronavirus', 'Medication', 'MonitorHeart', 'Psychology', 'Healing'],
  'Technology': ['Code', 'Memory', 'Api', 'Storage', 'Hub', 'Terminal', 'DataObject', 'Functions', 'ViewModule'],
  'Law & Security': ['Gavel', 'Security', 'Shield'],
  'Finance': ['AttachMoney', 'Payments', 'TrendingUp', 'Receipt'],
  'Concepts': ['Lightbulb', 'Category', 'Topic', 'Label', 'AutoAwesome', 'Insights'],
  'Actions': ['Work', 'Create', 'Link', 'AccountTree', 'Build', 'Handshake', 'Explore'],
  'Other': ['Timeline', 'FormatQuote', 'EmojiEvents', 'Inventory2', 'Pets', 'MilitaryTech', 'HowToVote', 'Church', 'FileDownload'],
};
