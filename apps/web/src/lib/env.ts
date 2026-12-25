import { SHARED_DEFAULTS, isPlaceholderValue } from "@quizmentor/shared";

const defaultApiUrl = `http://localhost:${SHARED_DEFAULTS.apiPort}`;

const firebaseConfig = {
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY ?? "",
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN ?? "",
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ?? "",
  storageBucket: process.env.NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET ?? "",
  messagingSenderId: process.env.NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID ?? "",
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID ?? "",
} as const;

export const webEnv = {
  apiUrl: (process.env.NEXT_PUBLIC_API_URL || defaultApiUrl).replace(/\/+$/, ""),
  firebase: firebaseConfig,
  isFirebaseConfigured:
    !isPlaceholderValue(firebaseConfig.apiKey) &&
    !isPlaceholderValue(firebaseConfig.authDomain) &&
    !isPlaceholderValue(firebaseConfig.projectId) &&
    !isPlaceholderValue(firebaseConfig.appId),
} as const;
