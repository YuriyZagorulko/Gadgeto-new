import {createNavigation} from 'next-intl/navigation';
import {routing} from './routing';

/** Single `createNavigation` instance for the whole app. */
export const navigation = createNavigation(routing);

export const {Link, redirect, usePathname, getPathname, useRouter: useBaseRouter} =
  navigation;
